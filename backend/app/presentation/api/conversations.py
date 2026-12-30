from __future__ import annotations

import base64
import logging
import uuid

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from pydantic import TypeAdapter
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.shared.core.deps import RequireAgent, RequireOwner, RequireViewer
from app.shared.core.phone import is_owner_display_name, is_owner_jid, is_lid_placeholder, is_placeholder_contact_name, is_valid_whatsapp_phone, normalize_phone
from app.config import settings
from app.infrastructure.persistence.database import get_db
from app.domain.entities import Conversation, Message, Tenant, User, WhatsAppSession
from app.domain.entities.enums import ConversationInterest, ConversationMode, MessageSource, UserRole
from app.application.whatsapp.whatsapp_status import can_send_whatsapp
from app.application.conversations.send_once import send_once
from app.presentation.schemas.whatsapp import (
    ConversationAiUpdate,
    ConversationAssigneeUpdate,
    ConversationInterestUpdate,
    ConversationNotesUpdate,
    ConversationLiveSyncResponse,
    ConversationModeUpdate,
    ConversationResponse,
    MessageResponse,
    SendMessageRequest,
    SendShortcutRequest,
    serialize_conversation,
)
from app.application.realtime.realtime_service import publish_conversation_updated
from app.infrastructure.evolution.evolution_client import EvolutionAPIError, evolution_client
from app.application.billing.tenant_service import log_audit
from app.application.whatsapp.messaging_policy import MessagingPolicyError
from app.application.whatsapp.whatsapp_gateway import WhatsAppGatewayError
from app.application.whatsapp.whatsapp_service import (
    send_document_data_message,
    send_image_data_message,
    send_text_message,
    send_voice_data_message,
)
from app.application.ai.ai_memory_service import MAX_NOTES, NOTE_MAX_CHARS
from app.application.ai.ai_service import clear_awaiting_human, pause_ai_for_human
from app.application.ai.ai_shortcut_service import send_shortcut_content
from app.application.outbound.quick_shortcut_service import find_shortcut
from app.application.outbound.tenant_asset_service import read_chat_file, read_chat_image, read_chat_voice
from app.shared.core.rate_limit import enforce_rate_limit

router = APIRouter(prefix="/conversations", tags=["conversations"])
log = logging.getLogger(__name__)

# La lista de un negocio grande son miles de chats: se serializa una sola vez (en Rust) en vez de
# validarla otra vez con response_model, que duplicaba tiempo y memoria en cada llamada.
_CONVERSATION_LIST_ADAPTER = TypeAdapter(list[ConversationResponse])
# Consultar a Evolution por todos los contactos/chats es caro: una vez cada 5 min por instancia basta.
_NAMES_API_MIN_INTERVAL_SECONDS = 300


def _names_api_allowed(instance_name: str) -> bool:
    try:
        from app.infrastructure.cache.redis_client import get_redis

        return bool(get_redis().set(f"conv:names_api:{instance_name}", "1", nx=True, ex=_NAMES_API_MIN_INTERVAL_SECONDS))
    except Exception:
        return True


def _cached_names_lookup(instance_name: str):
    """Índice de nombres de Evolution: se rearma como mucho cada 2 min por instancia.

    El panel pide la lista seguido; sin esta caché cada llamada volvía a leer todos los
    contactos y chats de Evolution aunque el cliente solo tuviera unos pocos nombres vacíos.
    """
    import json

    from app.application.sync.contact_identity_service import (
        ContactNamesLookup,
        build_contact_names_lookup,
    )

    cache_key = f"conv:names_lookup:{instance_name}"
    try:
        from app.infrastructure.cache.redis_client import get_redis

        raw = get_redis().get(cache_key)
        if raw:
            data = json.loads(raw)
            return ContactNamesLookup(
                jid_names=data.get("jid_names") or {},
                phone_names=data.get("phone_names") or {},
                lid_to_phone=data.get("lid_to_phone") or {},
                phone_to_lid=data.get("phone_to_lid") or {},
            )
    except Exception:
        pass

    lookup = build_contact_names_lookup(
        instance_name, use_api=_names_api_allowed(instance_name)
    )
    try:
        from app.infrastructure.cache.redis_client import get_redis

        get_redis().set(
            cache_key,
            json.dumps(
                {
                    "jid_names": lookup.jid_names,
                    "phone_names": lookup.phone_names,
                    "lid_to_phone": lookup.lid_to_phone,
                    "phone_to_lid": lookup.phone_to_lid,
                }
            ),
            ex=120,
        )
    except Exception:
        pass
    return lookup


def _last_messages_by_conversation(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    archived: Optional[bool],
) -> tuple[dict, dict]:
    """Último mensaje de cada chat con un índice por conversación, sin ordenar todos los mensajes."""
    archived_sql = ""
    if archived is True:
        archived_sql = "AND c.is_archived IS TRUE"
    elif archived is False:
        archived_sql = "AND c.is_archived IS FALSE"
    rows = db.execute(
        text(
            f"""
            SELECT c.id, lm.created_at, left(lm.body, 80)
            FROM conversations c
            JOIN LATERAL (
                SELECT created_at, body
                FROM messages m
                WHERE m.conversation_id = c.id
                ORDER BY m.created_at DESC
                LIMIT 1
            ) lm ON TRUE
            WHERE c.tenant_id = CAST(:tenant_id AS uuid)
              AND c.whatsapp_connection_id = CAST(:connection_id AS uuid)
              {archived_sql}
            """
        ),
        {"tenant_id": str(tenant_id), "connection_id": str(connection_id)},
    ).all()
    mx_map: dict = {}
    preview_map: dict = {}
    for cid, created_at, body in rows:
        mx_map[cid] = created_at
        if body:
            preview_map[cid] = str(body)[:80]
    return mx_map, preview_map


def _pause_ai_before_human_send(db: Session, tenant_id: uuid.UUID, conversation: Conversation, *, reason: str) -> None:
    """Si una asesora escribe o marca el chat, la IA se aparta de inmediato en ese hilo."""
    if pause_ai_for_human(conversation, reason=reason):
        db.flush()
        publish_conversation_updated(tenant_id, conversation)


def _send_failed(exc: Exception) -> HTTPException:
    if isinstance(exc, MessagingPolicyError):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=502, detail=str(exc))


def _assignee_map(db: Session, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, User]:
    ids = [uid for uid in user_ids if uid]
    if not ids:
        return {}
    rows = db.query(User).filter(User.id.in_(ids)).all()
    return {row.id: row for row in rows}


def _assignee_fields(
    conversation: Conversation,
    users_by_id: dict[uuid.UUID, User] | None = None,
    *,
    db: Session | None = None,
) -> tuple[str, str | None]:
    assigned_id = getattr(conversation, "assigned_user_id", None)
    if not assigned_id:
        return "", None
    user = (users_by_id or {}).get(assigned_id)
    if user is None and db is not None:
        user = db.get(User, assigned_id)
    if user is None or not user.is_active:
        return "", None
    return (user.full_name or "").strip(), user.color


def _to_conversation_response(
    conversation: Conversation,
    *,
    display_name_override: str | None = None,
    last_message_at_override: datetime | None = None,
    last_message_preview: str = "",
    linked_phone: str | None = None,
    users_by_id: dict[uuid.UUID, User] | None = None,
    db: Session | None = None,
) -> ConversationResponse:
    assignee_name, assignee_color = _assignee_fields(
        conversation, users_by_id, db=db
    )
    data = serialize_conversation(
        conversation,
        display_name_override=display_name_override,
        last_message_preview=last_message_preview,
        linked_phone=linked_phone,
        assignee_name=assignee_name,
        assignee_color=assignee_color,
    )
    if last_message_at_override is not None:
        data["last_message_at"] = last_message_at_override
    return ConversationResponse.model_validate(data)


def _linked_phone_for_conversation(lid_to_phone: dict[str, str], conversation: Conversation) -> str:
    jid = (conversation.contact_jid or "").strip()
    if jid.endswith("@lid"):
        return lid_to_phone.get(jid, "")
    if is_lid_placeholder(conversation.contact_phone):
        return lid_to_phone.get(f"{conversation.contact_phone[4:]}@lid", "")
    return ""


def _load_lid_phone_map(db: Session, tenant_id: uuid.UUID, session: WhatsAppSession) -> dict[str, str]:
    if not session.active_connection_id:
        return {}
    from app.application.conversations.contact_resolver_service import _load_link_maps

    lid_to_phone, _ = _load_link_maps(
        db,
        tenant_id=tenant_id,
        whatsapp_connection_id=session.active_connection_id,
    )
    return lid_to_phone


def _conversation_api_response(
    db: Session,
    tenant_id: uuid.UUID,
    conversation: Conversation,
) -> ConversationResponse:
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == tenant_id)
        .first()
    )
    linked = ""
    if session:
        lid_to_phone = _load_lid_phone_map(db, tenant_id, session)
        linked = _linked_phone_for_conversation(lid_to_phone, conversation)
    return _to_conversation_response(conversation, linked_phone=linked, db=db)


@router.get("", response_model=list[ConversationResponse])
def list_conversations(
    current: RequireViewer,
    db: Session = Depends(get_db),
    archived: Optional[bool] = None,
):
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    from app.application.conversations.whatsapp_conversation_service import (
        conversations_visible_for_tenant,
        ensure_whatsapp_binding_ready,
    )

    if tenant is None or session is None:
        return []

    if ensure_whatsapp_binding_ready(db, tenant=tenant, session=session):
        db.commit()
        db.refresh(session)

    if not conversations_visible_for_tenant(db, tenant=tenant, session=session):
        return []

    from app.application.chatwoot.chatwoot_inbox_sync import sync_chatwoot_inbox
    from app.application.chatwoot.chatwoot_service import (
        chatwoot_sync_mode,
        ensure_chatwoot_integration,
    )

    if chatwoot_sync_mode():
        if ensure_chatwoot_integration(db, tenant=tenant, session=session):
            db.commit()
        sync_chatwoot_inbox(db, tenant=tenant, session=session)

    query = (
        db.query(Conversation)
        .filter(
            Conversation.tenant_id == current.tenant_id,
            Conversation.whatsapp_connection_id == session.active_connection_id,
        )
    )
    if archived is True:
        query = query.filter(Conversation.is_archived.is_(True))
    elif archived is False:
        query = query.filter(Conversation.is_archived.is_(False))

    from app.domain.entities.enums import WhatsAppStatus

    conv_count_pre = query.count()
    wa_connected = tenant.whatsapp_status == WhatsAppStatus.CONNECTED.value
    if archived is not False and wa_connected and not chatwoot_sync_mode():
        from app.application.sync.sync_scheduler import schedule_whatsapp_sync

        if conv_count_pre == 0:
            schedule_whatsapp_sync(
                current.tenant_id,
                wait_for_history=False,
                delay_seconds=0,
                silent=True,
                debounce=True,
            )
        elif conv_count_pre < 10 and settings.evolution_database_url:
            try:
                from app.infrastructure.evolution.evolution_store import fetch_stored_counts

                evo_chats = fetch_stored_counts(
                    settings.evolution_database_url, session.instance_name
                ).get("chats", 0)
                if evo_chats > conv_count_pre + 5:
                    schedule_whatsapp_sync(
                        current.tenant_id,
                        wait_for_history=False,
                        delay_seconds=0,
                        silent=True,
                        debounce=True,
                    )
            except Exception:
                pass

    # last_message_at ya se mantiene al guardar cada mensaje: no hace falta recalcular
    # el máximo de todos los mensajes del negocio en cada refresco del panel.
    rows = query.order_by(
        Conversation.last_message_at.desc().nullslast(),
        Conversation.created_at.desc(),
    ).all()
    from app.application.conversations.client_stage import sync_paid_conversations

    if sync_paid_conversations(db, rows):
        db.commit()
    owner_jid = session.bound_owner_jid or ""
    owner_phone = normalize_phone(session.phone_number or "")
    from app.application.whatsapp.whatsapp_status import build_owner_display_names

    owner_names = build_owner_display_names(session)
    visible = []
    for row in rows:
        if owner_phone and normalize_phone(row.contact_phone) == owner_phone:
            continue
        if is_owner_jid(row.contact_jid or "", owner_jid=owner_jid, owner_phone=owner_phone):
            continue
        if owner_names and is_owner_display_name(row.contact_name, owner_names):
            continue
        visible.append(row)

    mx_map: dict = {}
    preview_map: dict = {}
    if visible:
        mx_map, preview_map = _last_messages_by_conversation(
            db,
            tenant_id=current.tenant_id,
            connection_id=session.active_connection_id,
            archived=archived,
        )

        # Ocultar fantasmas @lid sin mensajes (chats.set vacíos).
        visible = [
            row
            for row in visible
            if row.id in mx_map
            or is_valid_whatsapp_phone(row.contact_phone)
            or not is_placeholder_contact_name(row.contact_name, row.contact_phone)
        ]
        placeholders = [
            row
            for row in visible
            if is_placeholder_contact_name(row.contact_name, row.contact_phone)
        ]
    else:
        placeholders = []

    names_lookup = None
    if (
        not chatwoot_sync_mode()
        and placeholders
        and session.instance_name
        and settings.evolution_database_url
    ):
        from app.application.sync.contact_identity_service import (
            apply_names_lookup_to_conversations,
        )
        from app.application.sync.contact_name_cache_service import (
            apply_cached_names_to_conversations,
        )

        # Limpiar nombres fantasma guardados por syncs anteriores.
        for row in placeholders:
            if str(row.contact_name or "").strip().lower() == "contacto":
                row.contact_name = ""

        try:
            cache_fixed = apply_cached_names_to_conversations(
                placeholders, session.instance_name, owner_names=owner_names
            )
            if cache_fixed:
                db.commit()
            names_lookup = _cached_names_lookup(session.instance_name)
            names_fixed = apply_names_lookup_to_conversations(
                placeholders,
                names_lookup,
                owner_names=owner_names,
            )
            if names_fixed:
                db.commit()
        except Exception:
            names_lookup = None

    # Si last_message_at quedó atrás de un mensaje, el orden sigue siendo el del último mensaje real.
    visible.sort(
        key=lambda row: (
            mx_map.get(row.id) or row.last_message_at or row.created_at,
            row.created_at,
        ),
        reverse=True,
    )

    responses = []
    lid_to_phone = _load_lid_phone_map(db, current.tenant_id, session)
    users_by_id = _assignee_map(
        db, [row.assigned_user_id for row in visible if row.assigned_user_id]
    )
    for row in visible:
        override = None
        if names_lookup is not None and is_placeholder_contact_name(
            row.contact_name, row.contact_phone
        ):
            resolved = names_lookup.resolve_for_conversation(row, owner_names=owner_names)
            if resolved and not is_placeholder_contact_name(resolved, row.contact_phone):
                override = resolved
        responses.append(
            _to_conversation_response(
                row,
                display_name_override=override,
                last_message_at_override=mx_map.get(row.id) or row.last_message_at,
                last_message_preview=preview_map.get(row.id, ""),
                linked_phone=_linked_phone_for_conversation(lid_to_phone, row),
                users_by_id=users_by_id,
            )
        )
    # La conexión vuelve al pool antes de armar el JSON de miles de chats.
    db.close()
    return Response(
        content=_CONVERSATION_LIST_ADAPTER.dump_json(responses),
        media_type="application/json",
    )


@router.get("/{conversation_id}/messages", response_model=list[MessageResponse])
def list_messages(
    conversation_id: uuid.UUID,
    current: RequireViewer,
    db: Session = Depends(get_db),
):
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")

    messages = (
        db.query(Message)
        .filter(Message.conversation_id == conversation.id)
        .order_by(Message.created_at.asc())
        .all()
    )
    deduped: list[Message] = []
    seen_ids: set[str] = set()
    seen_bodies: set[str] = set()
    for msg in messages:
        if msg.evolution_message_id:
            if msg.evolution_message_id in seen_ids:
                continue
            seen_ids.add(msg.evolution_message_id)
        else:
            body_key = f"{msg.body}|{msg.created_at.isoformat()}|{msg.direction}"
            if body_key in seen_bodies:
                continue
            seen_bodies.add(body_key)
        deduped.append(msg)
    messages = deduped
    if conversation.unread_count:
        conversation.unread_count = 0
        db.commit()
    return messages


@router.post("/{conversation_id}/sync-live", response_model=ConversationLiveSyncResponse)
def sync_live_conversation(
    conversation_id: uuid.UUID,
    current: RequireViewer,
    db: Session = Depends(get_db),
):
    """Pull mensajes recientes (Chatwoot en modo CW; Evolution solo sin Chatwoot)."""
    from app.domain.entities.enums import WhatsAppStatus
    from app.application.chatwoot.chatwoot_service import chatwoot_sync_mode

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    if tenant is None or session is None:
        raise HTTPException(status_code=404, detail="Sesión no encontrada")
    if tenant.whatsapp_status != WhatsAppStatus.CONNECTED.value:
        raise HTTPException(status_code=409, detail="WhatsApp no conectado")

    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")

    if chatwoot_sync_mode() and conversation.chatwoot_conversation_id:
        from app.application.chatwoot.chatwoot_inbox_sync import sync_chatwoot_conversation

        imported = sync_chatwoot_conversation(
            db,
            tenant=tenant,
            session=session,
            chatwoot_conversation_id=int(conversation.chatwoot_conversation_id),
        )
        db.commit()
        messages = (
            db.query(Message)
            .filter(
                Message.tenant_id == tenant.id,
                Message.conversation_id == conversation.id,
            )
            .order_by(Message.created_at.asc())
            .all()
        )
        return ConversationLiveSyncResponse(
            imported=imported,
            message_count=len(messages),
            conversation_id=conversation.id,
            messages=[MessageResponse.model_validate(m) for m in messages],
        )

    from app.application.sync.live_sync_service import pull_live_conversation_messages

    imported, messages = pull_live_conversation_messages(
        db,
        tenant=tenant,
        session=session,
        conversation=conversation,
    )
    db.refresh(conversation)
    return ConversationLiveSyncResponse(
        imported=imported,
        message_count=len(messages),
        conversation_id=conversation.id,
        messages=[MessageResponse.model_validate(m) for m in messages],
        conversation=_conversation_api_response(db, current.tenant_id, conversation),
    )


@router.post("/{conversation_id}/messages", response_model=MessageResponse, status_code=201)
def send_message(
    conversation_id: uuid.UUID,
    body: SendMessageRequest,
    request: Request,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    if tenant is None or session is None or conversation is None:
        raise HTTPException(status_code=404, detail="Conversación o WhatsApp no encontrado")

    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise HTTPException(status_code=409, detail=reason)

    reply_to = None
    if body.reply_to_message_id:
        reply_to = (
            db.query(Message)
            .filter(
                Message.id == body.reply_to_message_id,
                Message.tenant_id == current.tenant_id,
                Message.conversation_id == conversation.id,
            )
            .first()
        )

    def _send():
        try:
            _pause_ai_before_human_send(db, tenant.id, conversation, reason="agent_text")
            message = send_text_message(
                db,
                tenant=tenant,
                session=session,
                conversation=conversation,
                text=body.text.strip(),
                source=MessageSource.AGENT.value,
                reply_to=reply_to,
            )
            log_audit(
                db,
                tenant_id=tenant.id,
                user_id=current.id,
                action="message.sent_manual",
                details={"conversation_id": str(conversation.id)},
                ip_address=request.client.host if request.client else None,
            )
            db.commit()
            db.refresh(message)
        except (EvolutionAPIError, WhatsAppGatewayError) as exc:
            db.rollback()
            raise _send_failed(exc) from exc
        return message

    return send_once(db, request, current.tenant_id, _send)


@router.post("/{conversation_id}/messages/image", response_model=MessageResponse, status_code=201)
def send_image(
    conversation_id: uuid.UUID,
    request: Request,
    current: RequireAgent,
    file: UploadFile = File(...),
    caption: str = Form("", max_length=1024),
    db: Session = Depends(get_db),
):
    """Foto que el dueño pega (Cmd+V), arrastra o adjunta en el chat."""
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    if tenant is None or session is None or conversation is None:
        raise HTTPException(status_code=404, detail="Conversación o WhatsApp no encontrado")

    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise HTTPException(status_code=409, detail=reason)

    enforce_rate_limit(
        f"chat:image:{current.tenant_id}",
        limit=60,
        window_seconds=600,
        message="Enviaste muchas fotos seguidas. Espera un momento e intenta de nuevo.",
    )
    raw, mime = read_chat_image(file)
    extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[mime]
    def _send():
        try:
            _pause_ai_before_human_send(db, tenant.id, conversation, reason="agent_image")
            message = send_image_data_message(
                db,
                tenant=tenant,
                session=session,
                conversation=conversation,
                data_b64=base64.b64encode(raw).decode("ascii"),
                mimetype=mime,
                filename=f"foto.{extension}",
                caption=caption.strip(),
                source=MessageSource.AGENT.value,
            )
            log_audit(
                db,
                tenant_id=tenant.id,
                user_id=current.id,
                action="message.sent_image",
                details={"conversation_id": str(conversation.id), "bytes": len(raw)},
                ip_address=request.client.host if request.client else None,
            )
            db.commit()
            db.refresh(message)
        except (EvolutionAPIError, WhatsAppGatewayError) as exc:
            db.rollback()
            raise _send_failed(exc) from exc
        return message

    return send_once(db, request, current.tenant_id, _send)


def _chat_send_target(db: Session, tenant_id: uuid.UUID, conversation_id: uuid.UUID):
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    session = db.query(WhatsAppSession).filter(WhatsAppSession.tenant_id == tenant_id).first()
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == tenant_id)
        .first()
    )
    if tenant is None or session is None or conversation is None:
        raise HTTPException(status_code=404, detail="Conversación o WhatsApp no encontrado")
    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise HTTPException(status_code=409, detail=reason)
    return tenant, session, conversation


@router.post("/{conversation_id}/messages/audio", response_model=MessageResponse, status_code=201)
def send_voice_note(
    conversation_id: uuid.UUID,
    request: Request,
    current: RequireAgent,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Nota de voz grabada con el micrófono del chat."""
    tenant, session, conversation = _chat_send_target(db, current.tenant_id, conversation_id)
    enforce_rate_limit(
        f"chat:audio:{current.tenant_id}",
        limit=60,
        window_seconds=600,
        message="Enviaste muchas notas de voz seguidas. Espera un momento e intenta de nuevo.",
    )
    raw, mime = read_chat_voice(file)
    def _send():
        try:
            _pause_ai_before_human_send(db, tenant.id, conversation, reason="agent_voice")
            message = send_voice_data_message(
                db,
                tenant=tenant,
                session=session,
                conversation=conversation,
                data_b64=base64.b64encode(raw).decode("ascii"),
                mimetype=mime,
                source=MessageSource.AGENT.value,
            )
            log_audit(
                db,
                tenant_id=tenant.id,
                user_id=current.id,
                action="message.sent_voice",
                details={"conversation_id": str(conversation.id), "bytes": len(raw)},
                ip_address=request.client.host if request.client else None,
            )
            db.commit()
            db.refresh(message)
        except (EvolutionAPIError, WhatsAppGatewayError) as exc:
            db.rollback()
            raise _send_failed(exc) from exc
        return message

    return send_once(db, request, current.tenant_id, _send)


@router.post("/{conversation_id}/messages/file", response_model=MessageResponse, status_code=201)
def send_chat_file(
    conversation_id: uuid.UUID,
    request: Request,
    current: RequireAgent,
    file: UploadFile = File(...),
    caption: str = Form("", max_length=1024),
    db: Session = Depends(get_db),
):
    """Documento que el dueño adjunta con el «+» del chat (PDF, Word, Excel, videos…)."""
    tenant, session, conversation = _chat_send_target(db, current.tenant_id, conversation_id)
    enforce_rate_limit(
        f"chat:file:{current.tenant_id}",
        limit=40,
        window_seconds=600,
        message="Enviaste muchos archivos seguidos. Espera un momento e intenta de nuevo.",
    )
    raw, mime, name = read_chat_file(file)
    def _send():
        try:
            _pause_ai_before_human_send(db, tenant.id, conversation, reason="agent_file")
            message = send_document_data_message(
                db,
                tenant=tenant,
                session=session,
                conversation=conversation,
                data_b64=base64.b64encode(raw).decode("ascii"),
                mimetype=mime,
                file_name=name,
                caption=caption.strip(),
                source=MessageSource.AGENT.value,
            )
            log_audit(
                db,
                tenant_id=tenant.id,
                user_id=current.id,
                action="message.sent_file",
                details={"conversation_id": str(conversation.id), "bytes": len(raw), "mimetype": mime},
                ip_address=request.client.host if request.client else None,
            )
            db.commit()
            db.refresh(message)
        except (EvolutionAPIError, WhatsAppGatewayError) as exc:
            db.rollback()
            raise _send_failed(exc) from exc
        return message

    return send_once(db, request, current.tenant_id, _send)


@router.post("/{conversation_id}/messages/shortcut", response_model=MessageResponse, status_code=201)
def send_shortcut_message(
    conversation_id: uuid.UUID,
    body: SendShortcutRequest,
    request: Request,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    if tenant is None or session is None or conversation is None:
        raise HTTPException(status_code=404, detail="Conversación o WhatsApp no encontrado")

    shortcut = find_shortcut(db, tenant.id, body.shortcut_id)
    if shortcut is None:
        raise HTTPException(status_code=404, detail="Atajo no encontrado")

    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise HTTPException(status_code=409, detail=reason)

    try:
        _pause_ai_before_human_send(db, tenant.id, conversation, reason="agent_shortcut")
        message = send_shortcut_content(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            shortcut=shortcut,
            source=MessageSource.AGENT.value,
        )
        log_audit(
            db,
            tenant_id=tenant.id,
            user_id=current.id,
            action="message.sent_shortcut",
            details={
                "conversation_id": str(conversation.id),
                "shortcut_id": body.shortcut_id,
                "shortcut_label": shortcut.get("label"),
            },
            ip_address=request.client.host if request.client else None,
        )
        db.commit()
        db.refresh(message)
    except (EvolutionAPIError, WhatsAppGatewayError) as exc:
        db.rollback()
        raise _send_failed(exc) from exc

    return message


@router.patch("/{conversation_id}/mode", response_model=ConversationResponse)
def update_conversation_mode(
    conversation_id: uuid.UUID,
    body: ConversationModeUpdate,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")

    conversation.mode = body.mode
    if body.mode == ConversationMode.MANUAL.value:
        conversation.ai_active = False
        conversation.ai_override_global = False
        conversation.ai_set_by_agent = True
    db.commit()
    clear_awaiting_human(conversation.id)
    db.refresh(conversation)
    publish_conversation_updated(current.tenant_id, conversation)
    return _conversation_api_response(db, current.tenant_id, conversation)


@router.patch("/{conversation_id}/ai", response_model=ConversationResponse)
def update_conversation_ai(
    conversation_id: uuid.UUID,
    body: ConversationAiUpdate,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    conversation.ai_active = body.ai_active
    conversation.ai_set_by_agent = True
    conversation.ai_override_global = bool(body.ai_active and tenant and not tenant.ai_global_enabled)
    if body.ai_active:
        conversation.mode = ConversationMode.AUTO.value
    db.commit()
    clear_awaiting_human(conversation.id)
    db.refresh(conversation)
    publish_conversation_updated(current.tenant_id, conversation)
    if body.ai_active:
        from app.application.ai.ai_service import mark_ai_enabled_by_owner, maybe_schedule_ai_for_conversation

        mark_ai_enabled_by_owner(conversation.id)
        scheduled = maybe_schedule_ai_for_conversation(
            db,
            tenant_id=current.tenant_id,
            conversation_id=conversation.id,
        )
        if not scheduled:
            log.info(
                "IA no reprogramada al activar conv=%s (modo manual, sin mensaje entrante o ya respondido)",
                conversation_id,
            )
    return _conversation_api_response(db, current.tenant_id, conversation)


@router.patch("/{conversation_id}/interest", response_model=ConversationResponse)
def update_conversation_interest(
    conversation_id: uuid.UUID,
    body: ConversationInterestUpdate,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    """Marca conversación como interesada / no interesada (panel)."""
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")

    conversation.interest_status = body.interest_status
    # Pagó es una etiqueta de la venta. Interesado y no interesado pasan el chat a una persona.
    if body.interest_status in (
        ConversationInterest.INTERESTED.value,
        ConversationInterest.NOT_INTERESTED.value,
    ):
        conversation.ai_active = False
        conversation.ai_override_global = False
        conversation.mode = ConversationMode.MANUAL.value
        conversation.ai_set_by_agent = True
    db.commit()
    clear_awaiting_human(conversation.id)
    db.refresh(conversation)
    publish_conversation_updated(current.tenant_id, conversation)
    return _conversation_api_response(db, current.tenant_id, conversation)


@router.patch("/{conversation_id}/notes", response_model=ConversationResponse)
def update_conversation_notes(
    conversation_id: uuid.UUID,
    body: ConversationNotesUpdate,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    """El dueño corrige lo que la IA recuerda del cliente (una nota por línea)."""
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == current.tenant_id)
        .first()
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")
    lines = [" ".join(line.split())[:NOTE_MAX_CHARS] for line in body.client_notes.splitlines()]
    conversation.client_notes = "\n".join([line for line in lines if line][:MAX_NOTES]) or None
    db.commit()
    db.refresh(conversation)
    publish_conversation_updated(current.tenant_id, conversation)
    return _conversation_api_response(db, current.tenant_id, conversation)


@router.patch("/{conversation_id}/assignee", response_model=ConversationResponse)
def update_conversation_assignee(
    conversation_id: uuid.UUID,
    body: ConversationAssigneeUpdate,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    """Marca de quién es el chat. Solo negocios con chat_assignees (p. ej. Costuras)."""
    from app.application.platform.tenant_overrides import feature_allowed
    from app.domain.entities import Tenant

    tenant = db.get(Tenant, current.tenant_id)
    if tenant is None or not feature_allowed(tenant, "chat_assignees"):
        raise HTTPException(
            status_code=403,
            detail="Este negocio no usa marca de asesores",
        )

    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == current.tenant_id)
        .first()
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")

    is_owner = current.role == UserRole.OWNER.value
    target_id = body.user_id
    current_assignee = conversation.assigned_user_id

    if target_id is not None:
        target = (
            db.query(User)
            .filter(
                User.id == target_id,
                User.tenant_id == current.tenant_id,
                User.is_active.is_(True),
            )
            .first()
        )
        if target is None:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        if not is_owner and target_id != current.id:
            raise HTTPException(
                status_code=403,
                detail="Solo puedes marcar el chat como tuyo",
            )

    # Pegajoso: si ya hay marca, no se cambia ni se quita (ni dueño desde el panel).
    # Solo se puede marcar un chat libre como «mío».
    if current_assignee is not None:
        if target_id == current_assignee:
            return _conversation_api_response(db, current.tenant_id, conversation)
        raise HTTPException(
            status_code=403,
            detail="Este chat ya está marcado y no se puede cambiar",
        )

    if target_id is None:
        raise HTTPException(
            status_code=403,
            detail="No se puede quitar la marca de un chat",
        )

    conversation.assigned_user_id = target_id
    # Al marcar «mío», la IA se aparta: evita que Dayana/Milena y el bot hablen el mismo hilo.
    pause_ai_for_human(conversation, reason="assignee_claim")
    db.commit()
    db.refresh(conversation)
    publish_conversation_updated(current.tenant_id, conversation)
    return _conversation_api_response(db, current.tenant_id, conversation)


@router.delete("/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: uuid.UUID,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    """Borra el chat y los datos de ese contacto solo dentro del negocio del dueño."""
    from app.application.privacy.retention_service import delete_conversation_data

    deleted = delete_conversation_data(db, tenant_id=current.tenant_id, conversation_id=conversation_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="conversation.deleted",
        message=str(conversation_id),
    )
    db.commit()
    return Response(status_code=204)


@router.post("/{conversation_id}/ai/trigger", status_code=202)
def trigger_conversation_ai(
    conversation_id: uuid.UUID,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    """Reintenta responder al último mensaje entrante con IA."""
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")

    from app.application.ai.ai_service import ai_block_reason, maybe_schedule_ai_for_conversation

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")

    reason = ai_block_reason(tenant, conversation)
    if reason:
        raise HTTPException(status_code=409, detail=reason)

    if not maybe_schedule_ai_for_conversation(
        db,
        tenant_id=current.tenant_id,
        conversation_id=conversation.id,
        allow_stale=True,
    ):
        raise HTTPException(
            status_code=409,
            detail="No hay mensaje entrante pendiente de respuesta",
        )
    return {"queued": True}


# ──────────────────────────────────────────────────────────────
# Media
# ──────────────────────────────────────────────────────────────

@router.get("/{conversation_id}/messages/{message_id}/media")
def get_message_media(
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    current: RequireViewer,
    db: Session = Depends(get_db),
):
    """Descarga media de un mensaje desde Evolution API y lo retorna en base64."""
    from fastapi.responses import JSONResponse

    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.tenant_id == current.tenant_id,
        )
        .first()
    )
    message = (
        db.query(Message)
        .filter(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
        )
        .first()
    )
    if conversation is None or message is None:
        raise HTTPException(status_code=404, detail="Mensaje no encontrado")

    from app.application.messaging.media_fetch_service import MediaFetchError, fetch_message_media

    try:
        media = fetch_message_media(
            db, tenant_id=current.tenant_id, conversation=conversation, message=message
        )
    except MediaFetchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return JSONResponse(media)
