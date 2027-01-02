from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import func, inspect, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.shared.core.phone import (
    is_lid_placeholder,
    is_placeholder_contact_name,
    is_valid_whatsapp_phone,
    jid_to_phone,
    lid_jid_from_lid_phone,
    normalize_phone,
    pair_lid_phone_from_message_key,
    phone_match_tail,
    phone_to_evolution_number,
    resolve_contact_phone,
)
from app.domain.entities import (
    Conversation,
    ConversationStatus,
    Message,
    MessageDirection,
    MessageSource,
    MessageStatus,
    Tenant,
    WhatsAppSession,
    WhatsAppStatus,
)
from app.infrastructure.cache.redis_client import publish_event, tenant_cache_key
from app.application.sync.contact_identity_service import apply_identity_to_conversation
from app.application.realtime.realtime_service import publish_message_event
from app.application.whatsapp.whatsapp_status import (
    apply_session_status,
    classify_disconnect,
    resolve_whatsapp_status,
)

log = logging.getLogger(__name__)


def bump_conversation_last_message_at(
    conversation: Conversation,
    ts: Optional[datetime],
) -> None:
    """Mantiene el orden de chats alineado con el último mensaje real."""
    if ts is None:
        return
    if conversation.last_message_at is None or ts > conversation.last_message_at:
        conversation.last_message_at = ts


def _find_existing_message(
    db: Session,
    *,
    tenant_id: UUID,
    conversation_id: UUID,
    evolution_message_id: str,
    body: str,
    created_at: Optional[datetime] = None,
) -> Optional[Message]:
    if evolution_message_id:
        existing = (
            db.query(Message)
            .filter(
                Message.tenant_id == tenant_id,
                Message.evolution_message_id == evolution_message_id,
            )
            .first()
        )
        if existing:
            return existing

    normalized = body.strip()
    if not normalized:
        return None

    query = db.query(Message).filter(
        Message.conversation_id == conversation_id,
        Message.body == normalized,
    )
    if evolution_message_id:
        # Con id, el texto igual solo delata el eco de un mensaje del panel guardado aún sin
        # id. Dos mensajes con ids distintos ("hola" y "hola") son dos mensajes reales.
        query = query.filter(Message.evolution_message_id.is_(None))
    if created_at is not None:
        from datetime import timedelta

        window_start = created_at - timedelta(seconds=5)
        window_end = created_at + timedelta(seconds=5)
        query = query.filter(
            Message.created_at >= window_start,
            Message.created_at <= window_end,
        )
    return query.order_by(Message.created_at.asc()).first()


_MEDIA_BODY_TYPES = ("image", "video", "audio", "sticker", "document", "ptt")


def _detect_media_type_from_body(body: str) -> Optional[str]:
    """Devuelve el tipo de media si el body es un placeholder como [image], None si no."""
    b = (body or "").strip().lower()
    for mt in _MEDIA_BODY_TYPES:
        if b.startswith(f"[{mt}"):
            return mt
    return None


# Línea que solo imita un archivo: «📄 portafolio.pdf». No es el documento.
_COPIED_FILE_LINE_RE = re.compile(
    r"^\s*📄\s*\S.*$|^\s*\S[\w .()\[\]-]{0,120}\.(?:pdf|docx?|xlsx?)\s*$",
    re.IGNORECASE,
)


def without_copied_file_marker(message: str) -> str:
    """Quita el nombre del archivo cuando se escribió como si eso fuera el documento."""
    kept = [line for line in (message or "").splitlines() if not _COPIED_FILE_LINE_RE.match(line)]
    cleaned = "\n".join(kept)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def is_media_placeholder_text(body: str) -> bool:
    """True si el texto es solo un placeholder interno ([audio], [image], …) sin nada útil que enviar."""
    text = (body or "").strip()
    if not text:
        return False
    media_type = _detect_media_type_from_body(text)
    if not media_type:
        return False
    # "[audio]" o "[image]" solos; si hay caption real después del salto, no es placeholder vacío.
    return not media_caption(text)


def media_caption(body: str) -> str:
    """Texto que acompaña un media: "[image]\\n¿tienen esta?" → "¿tienen esta?"."""
    if not _detect_media_type_from_body(body):
        return ""
    return (body or "").strip().partition("\n")[2].strip()


def text_for_ai(message) -> str:
    """Lo que la IA debe leer: transcripción del audio, descripción de la imagen + su texto, o el texto."""
    from app.application.ai.prompt_guard import visible_text

    body = visible_text(message.body or "")
    media_type = _detect_media_type_from_body(body)
    if not media_type:
        return body
    transcript = visible_text(message.transcript or "")
    if media_type in ("audio", "ptt"):
        # Sin transcripción se deja el placeholder para que is_respondable_text lo ignore.
        return transcript or body
    described = f"(imagen: {transcript})" if transcript else ""
    caption = visible_text(media_caption(body))
    return " ".join(p for p in (described, caption) if p) or body


def is_reaction_only(body: str) -> bool:
    """Reacciones (❤️, 👍) y mensajes de solo emojis: el cliente no espera respuesta.
    «???» o «🤔?» sí la esperan: está confundido o reclamando algo."""
    text = (body or "").strip()
    if text.lower().startswith("[reaction"):
        return True
    return not any(ch.isalnum() or ch in "?¿" for ch in text)


def _extract_message_body(message_obj: dict) -> str:
    if not isinstance(message_obj, dict):
        return ""
    wrapped = message_obj.get("documentWithCaptionMessage")
    if isinstance(wrapped, dict) and isinstance(wrapped.get("message"), dict):
        message_obj = wrapped["message"]
    document = message_obj.get("documentMessage")
    if isinstance(document, dict):
        name = str(document.get("fileName") or document.get("title") or "").strip()
        caption = str(document.get("caption") or "").strip()
        return "\n".join(p for p in ("[document]", name, caption if caption != name else "") if p)
    for key in (
        "conversation",
        "extendedTextMessage",
        "imageMessage",
        "videoMessage",
        "audioMessage",
        "documentMessage",
        "stickerMessage",
        "contactMessage",
        "locationMessage",
        "reactionMessage",
        "pollCreationMessage",
        "pollUpdateMessage",
        "buttonsMessage",
        "listMessage",
        "templateMessage",
    ):
        value = message_obj.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, dict) and key in ("imageMessage", "videoMessage"):
            # Conservar el marcador de media aunque traiga texto, o la foto se pierde.
            label = key.replace("Message", "")
            caption = str(value.get("caption") or "").strip()
            return f"[{label}]\n{caption}" if caption else f"[{label}]"
        if isinstance(value, dict):
            text = (
                value.get("text")
                or value.get("caption")
                or value.get("description")
                or value.get("title")
                or ""
            )
            if text:
                return str(text)
            if key == "reactionMessage":
                emoji = value.get("text")
                if emoji:
                    return str(emoji)
            if key == "contactMessage":
                vcard = value.get("displayName") or value.get("vcard")
                if vcard:
                    return f"[contacto: {vcard}]"
            if key == "locationMessage":
                return "[ubicación]"
            if key != "conversation":
                label = key.replace("Message", "").lower() or "archivo"
                return f"[{label}]"
    return ""


def extract_quote(item: dict) -> tuple[str, str]:
    """(id de WhatsApp, texto) del mensaje al que responde, o ("", "") si no es respuesta."""
    if not isinstance(item, dict):
        return "", ""
    contexts = [item.get("contextInfo")]
    message = item.get("message")
    if isinstance(message, dict):
        wrapped = message.get("documentWithCaptionMessage")
        if isinstance(wrapped, dict) and isinstance(wrapped.get("message"), dict):
            message = {**message, **wrapped["message"]}
        contexts += [v.get("contextInfo") for v in message.values() if isinstance(v, dict)]
    for ctx in contexts:
        if isinstance(ctx, dict) and ctx.get("stanzaId"):
            quoted = ctx.get("quotedMessage")
            body = _extract_message_body(quoted) if isinstance(quoted, dict) else ""
            return str(ctx["stanzaId"])[:128], body[:1000]
    return "", ""


def find_conversation_for_contact(
    db: Session,
    *,
    tenant_id: UUID,
    whatsapp_connection_id: UUID,
    contact_phone: str = "",
    contact_jid: str = "",
    instance_name: str = "",
) -> Optional[Conversation]:
    """Busca conversación existente tolerando @lid, E.164 y prefijos distintos."""
    jids_to_try: list[str] = []
    if contact_jid:
        jids_to_try.append(contact_jid)
    if is_lid_placeholder(contact_phone):
        derived = lid_jid_from_lid_phone(contact_phone)
        if derived and derived not in jids_to_try:
            jids_to_try.append(derived)

    phones_to_try: list[str] = []
    if contact_phone:
        phones_to_try.append(contact_phone)
    if is_valid_whatsapp_phone(contact_phone):
        normalized = normalize_phone(contact_phone)
        if normalized and normalized not in phones_to_try:
            phones_to_try.append(normalized)

    lid_to_phone: dict[str, str] = {}
    phone_to_lid: dict[str, str] = {}

    if instance_name:
        from app.config import settings
        from app.infrastructure.evolution.evolution_store import (
            fetch_bidirectional_lid_mappings,
            fetch_lid_jid_for_phone,
        )

        if settings.evolution_database_url:
            evo_lid, evo_phone = fetch_bidirectional_lid_mappings(
                settings.evolution_database_url, instance_name
            )
            lid_to_phone.update(evo_lid)
            phone_to_lid.update(evo_phone)
            for phone in list(phones_to_try):
                if not is_valid_whatsapp_phone(phone):
                    continue
                norm = normalize_phone(phone)
                lid_jid = phone_to_lid.get(phone_to_evolution_number(norm)) or phone_to_lid.get(norm)
                if not lid_jid:
                    lid_jid = fetch_lid_jid_for_phone(
                        settings.evolution_database_url, instance_name, norm
                    ) or ""
                if lid_jid and lid_jid not in jids_to_try:
                    jids_to_try.append(lid_jid)

    # Enrich LID mappings from app conversations that already have both @lid + real phone.
    # Use targeted queries instead of full-table scan to stay O(1) per JID/phone.
    for jid in list(jids_to_try):
        if not jid.endswith("@lid"):
            continue
        mapping_row = (
            db.query(Conversation)
            .filter(
                Conversation.tenant_id == tenant_id,
                Conversation.whatsapp_connection_id == whatsapp_connection_id,
                Conversation.contact_jid == jid,
            )
            .first()
        )
        if mapping_row:
            phone = str(mapping_row.contact_phone or "")
            if is_valid_whatsapp_phone(phone):
                norm = normalize_phone(phone)
                lid_to_phone.setdefault(jid, norm)
                phone_to_lid.setdefault(phone_to_evolution_number(norm), jid)
                phone_to_lid.setdefault(norm, jid)

    for jid in list(jids_to_try):
        if jid.endswith("@lid"):
            mapped = lid_to_phone.get(jid)
            if mapped and is_valid_whatsapp_phone(mapped):
                norm = normalize_phone(mapped)
                if norm not in phones_to_try:
                    phones_to_try.append(norm)
    for phone in list(phones_to_try):
        if not is_valid_whatsapp_phone(phone):
            continue
        norm = normalize_phone(phone)
        digits = phone_to_evolution_number(norm)
        lid_jid = phone_to_lid.get(digits) or phone_to_lid.get(norm)
        if lid_jid and lid_jid not in jids_to_try:
            jids_to_try.append(lid_jid)

    # Direct indexed lookups — uses ix_conversations_jid_lookup and existing phone index.
    for jid in jids_to_try:
        conversation = (
            db.query(Conversation)
            .filter(
                Conversation.tenant_id == tenant_id,
                Conversation.contact_jid == jid,
                Conversation.whatsapp_connection_id == whatsapp_connection_id,
            )
            .first()
        )
        if conversation:
            return conversation

    for phone in phones_to_try:
        conversation = (
            db.query(Conversation)
            .filter(
                Conversation.tenant_id == tenant_id,
                Conversation.contact_phone == phone,
                Conversation.whatsapp_connection_id == whatsapp_connection_id,
            )
            .first()
        )
        if conversation:
            return conversation

    # Tail-match fallback: only load rows when we have no direct match to avoid full scans.
    tail_phone = ""
    for phone in phones_to_try:
        if is_valid_whatsapp_phone(phone):
            tail_phone = phone
            break

    # Cada contacto nuevo pasa por aquí: el filtro va en SQL para no cargar en memoria
    # todos los chats del negocio (O(n) por mensaje en cuentas grandes).
    tail_digits = re.sub(r"\D", "", tail_phone)[-10:] if tail_phone else ""
    lid_placeholders: list[str] = []
    for jid in jids_to_try:
        lid_placeholders.append(f"lid:{jid}")
        if jid.endswith("@lid"):
            lid_placeholders.append(f"lid:{jid[:-4]}")
    candidate_filters = []
    if len(tail_digits) >= 10:
        candidate_filters.append(
            func.regexp_replace(Conversation.contact_phone, r"\D", "", "g").like(f"%{tail_digits}")
        )
    if jids_to_try:
        candidate_filters.append(Conversation.contact_jid.in_(jids_to_try))
        candidate_filters.append(Conversation.contact_phone.in_(lid_placeholders))

    if candidate_filters:
        app_rows = (
            db.query(Conversation)
            .filter(
                Conversation.tenant_id == tenant_id,
                Conversation.whatsapp_connection_id == whatsapp_connection_id,
                or_(*candidate_filters),
            )
            .limit(50)
            .all()
        )
        for conversation in app_rows:
            if tail_phone and phone_match_tail(conversation.contact_phone, tail_phone):
                return conversation
            for jid in jids_to_try:
                if conversation.contact_jid == jid:
                    return conversation
                if is_lid_placeholder(conversation.contact_phone):
                    if lid_jid_from_lid_phone(conversation.contact_phone) == jid:
                        return conversation

        # Name-based matching intentionally removed: matching conversations by cached
        # name is too unreliable — two different contacts can share a common name, and
        # @lid → name mappings from contacts.set are phone-book data that can be wrong.
        # Better to create a new conversation than to assign messages to the wrong one.

    return None


def get_or_create_conversation(
    db: Session,
    *,
    tenant_id: UUID,
    contact_phone: str,
    contact_name: str = "",
    contact_jid: str = "",
    whatsapp_connection_id: Optional[UUID] = None,
    instance_name: str = "",
    imported_legacy: bool = False,
) -> Conversation:
    if whatsapp_connection_id is None:
        raise ValueError("whatsapp_connection_id requerido para conversaciones WA")

    if is_valid_whatsapp_phone(contact_phone):
        contact_phone = normalize_phone(contact_phone)

    conversation = find_conversation_for_contact(
        db,
        tenant_id=tenant_id,
        whatsapp_connection_id=whatsapp_connection_id,
        contact_phone=contact_phone,
        contact_jid=contact_jid,
        instance_name=instance_name,
    )
    if conversation:
        apply_identity_to_conversation(
            conversation,
            contact_phone=contact_phone,
            contact_name=contact_name,
            contact_jid=contact_jid,
        )
        if contact_name and is_placeholder_contact_name(
            conversation.contact_name, conversation.contact_phone
        ):
            conversation.contact_name = contact_name
        return conversation

    conversation = Conversation(
        tenant_id=tenant_id,
        contact_phone=contact_phone,
        contact_name=(contact_name or (contact_phone if is_valid_whatsapp_phone(contact_phone) else ""))[:200],
        contact_jid=contact_jid or None,
        whatsapp_connection_id=whatsapp_connection_id,
        imported_legacy=imported_legacy,
    )
    # El webhook y el sync en vivo pueden crear el mismo chat a la vez desde otro proceso:
    # el savepoint evita que el choque con la restricción única tumbe la transacción
    # (y con ella el mensaje del cliente).
    try:
        with db.begin_nested():
            db.add(conversation)
    except IntegrityError:
        winner = find_conversation_for_contact(
            db,
            tenant_id=tenant_id,
            whatsapp_connection_id=whatsapp_connection_id,
            contact_phone=contact_phone,
            contact_jid=contact_jid,
            instance_name=instance_name,
        ) or (
            db.query(Conversation)
            .filter(
                Conversation.tenant_id == tenant_id,
                Conversation.whatsapp_connection_id == whatsapp_connection_id,
                Conversation.contact_phone == contact_phone,
            )
            .first()
        )
        if winner is None:
            raise
        log.info("Chat creado en paralelo; se reutiliza conv=%s", winner.id)
        return winner
    from app.application.appointments.appointment_service import relink_orphan_appointments

    if relink_orphan_appointments(db, conversation=conversation):
        log.info("Citas del cliente reenlazadas a su chat nuevo conv=%s", conversation.id)
    return conversation


def _save_message(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    direction: str,
    source: str,
    body: str,
    status: str,
    evolution_message_id: str,
    increment_unread: bool,
    created_at: Optional[datetime] = None,
    publish: bool = True,
    quoted_id: str = "",
    quoted_body: str = "",
) -> Message:
    ts = created_at or datetime.now(timezone.utc)
    existing = _find_existing_message(
        db,
        tenant_id=tenant.id,
        conversation_id=conversation.id,
        evolution_message_id=evolution_message_id or None,
        body=body,
        created_at=ts,
    )
    if existing:
        if evolution_message_id and not existing.evolution_message_id:
            # Sin el id, los checks de entregado/leído de este mensaje nunca lo encontrarían.
            existing.evolution_message_id = evolution_message_id
        if quoted_id and not existing.quoted_evolution_id:
            existing.quoted_evolution_id = quoted_id
            existing.quoted_body = quoted_body or None
        bump_conversation_last_message_at(conversation, ts)
        return existing

    message = Message(
        tenant_id=tenant.id,
        conversation_id=conversation.id,
        direction=direction,
        source=source,
        body=body.strip(),
        status=status,
        evolution_message_id=evolution_message_id or None,
        quoted_evolution_id=quoted_id or None,
        quoted_body=quoted_body or None,
    )
    message.created_at = ts
    bump_conversation_last_message_at(conversation, ts)

    try:
        with db.begin_nested():
            db.add(message)
            db.flush()
    except IntegrityError:
        # Otro webhook guardó el mismo id mientras este proceso hacía flush.
        existing = _find_existing_message(
            db,
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            evolution_message_id=evolution_message_id or None,
            body=body,
            created_at=ts,
        )
        if existing:
            return existing
        raise

    if increment_unread:
        if conversation in db and conversation.id is not None and not inspect(conversation).pending:
            # Atómico en SQL: dos mensajes simultáneos del mismo chat no se pisan el contador.
            conversation.unread_count = func.coalesce(Conversation.unread_count, 0) + 1
        else:
            conversation.unread_count = (conversation.unread_count or 0) + 1

    if publish:
        event_type = "message.in" if direction == MessageDirection.IN.value else "message.out"
        publish_message_event(tenant, conversation, message, event_type=event_type)
    return message


def save_inbound_message(
    db: Session,
    *,
    tenant: Tenant,
    evolution_message_id: str,
    remote_jid: str,
    body: str,
    push_name: str = "",
    message_key: Optional[dict] = None,
    lid_jid: str = "",
    whatsapp_connection_id: Optional[UUID] = None,
    instance_name: str = "",
    publish: bool = True,
    created_at: Optional[datetime] = None,
    live: Optional[bool] = None,
    quoted_id: str = "",
    quoted_body: str = "",
    ad_referral: Optional[dict] = None,
) -> Optional[Message]:
    """`live`: mensaje que acaba de llegar (puede activar la IA del chat). Por defecto sigue a
    `publish`; el webhook y el pull en vivo publican ellos mismos pero son tráfico en vivo."""
    if not body.strip() or whatsapp_connection_id is None:
        return None

    from app.application.conversations.contact_resolver_service import (
        resolve_canonical_conversation,
    )
    from app.application.whatsapp.whatsapp_status import build_owner_display_names

    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == tenant.id)
        .first()
    )
    owner_names = build_owner_display_names(session)
    inst = instance_name or (session.instance_name if session else "")

    conversation, phone, contact_jid = resolve_canonical_conversation(
        db,
        tenant_id=tenant.id,
        whatsapp_connection_id=whatsapp_connection_id,
        remote_jid=remote_jid,
        lid_jid=lid_jid,
        message_key=message_key,
        instance_name=inst,
        owner_names=owner_names,
        push_name=push_name,
    )

    if conversation is None:
        if not phone and not contact_jid:
            return None
        display_name = push_name
        if is_valid_whatsapp_phone(phone) and inst:
            from app.config import settings as app_settings

            if app_settings.evolution_database_url:
                from app.application.sync.contact_identity_service import resolve_contact_identity

                resolved = resolve_contact_identity(
                    remote_jid
                    or contact_jid
                    or f"{phone_to_evolution_number(phone)}@s.whatsapp.net",
                    {"pushName": push_name, "_owner_names": owner_names},
                    contacts_index={},
                    instance_name=inst,
                    dsn=app_settings.evolution_database_url,
                    key=message_key,
                    lid_jid=contact_jid,
                )
                if resolved:
                    _, _, display_name, _ = resolved
        conversation = get_or_create_conversation(
            db,
            tenant_id=tenant.id,
            contact_phone=phone or f"lid:{contact_jid.split('@')[0]}",
            contact_name=display_name,
            contact_jid=contact_jid,
            whatsapp_connection_id=whatsapp_connection_id,
            instance_name=inst,
        )
    elif push_name or is_valid_whatsapp_phone(phone):
        from app.config import settings as app_settings

        display_name = push_name
        if is_valid_whatsapp_phone(phone) and inst and app_settings.evolution_database_url:
            from app.application.sync.contact_identity_service import resolve_contact_identity

            resolved = resolve_contact_identity(
                remote_jid
                or contact_jid
                or f"{phone_to_evolution_number(phone)}@s.whatsapp.net",
                {"pushName": push_name, "_owner_names": owner_names},
                contacts_index={},
                instance_name=inst,
                dsn=app_settings.evolution_database_url,
                key=message_key,
                lid_jid=contact_jid,
            )
            if resolved:
                _, _, display_name, _ = resolved
        if display_name and not is_placeholder_contact_name(display_name, phone or conversation.contact_phone):
            from app.shared.core.phone import is_owner_display_name

            if not owner_names or not is_owner_display_name(display_name, owner_names):
                from app.application.sync.contact_identity_service import apply_identity_to_conversation

                verified_lid, _ = pair_lid_phone_from_message_key(message_key)
                safe_jid = conversation.contact_jid or ""
                if verified_lid:
                    safe_jid = verified_lid
                elif contact_jid and (
                    conversation.contact_jid == contact_jid
                    or is_lid_placeholder(conversation.contact_phone)
                ):
                    safe_jid = contact_jid
                apply_identity_to_conversation(
                    conversation,
                    contact_phone=phone or conversation.contact_phone,
                    contact_name=display_name,
                    contact_jid=safe_jid,
                )
    elif push_name and is_placeholder_contact_name(
        conversation.contact_name, conversation.contact_phone
    ):
        from app.shared.core.phone import is_owner_display_name

        if not owner_names or not is_owner_display_name(push_name, owner_names):
            conversation.contact_name = push_name

    if conversation.status == ConversationStatus.EXCLUDED.value:
        return None

    if ad_referral:
        from app.application.conversations.ad_referral_service import apply_ad_referral

        if apply_ad_referral(conversation, ad_referral) and publish:
            from app.application.realtime.realtime_service import publish_conversation_updated

            publish_conversation_updated(tenant.id, conversation)

    message = _save_message(
        db,
        tenant=tenant,
        conversation=conversation,
        direction=MessageDirection.IN.value,
        source=MessageSource.CONTACT.value,
        body=body,
        status=MessageStatus.RECEIVED.value,
        evolution_message_id=evolution_message_id,
        increment_unread=True,
        created_at=created_at,
        publish=publish,
        quoted_id=quoted_id,
        quoted_body=quoted_body,
    )

    from app.application.ai.ai_auto_enable_service import maybe_auto_enable_ai_for_inbound

    is_live = publish if live is None else live
    if is_live and maybe_auto_enable_ai_for_inbound(
        tenant=tenant,
        conversation=conversation,
        body=body,
        db=db,
    ):
        if publish:
            from app.application.realtime.realtime_service import publish_conversation_updated

            publish_conversation_updated(tenant.id, conversation)

    if is_live and message is not None:
        from app.application.conversations.client_stage import note_inbound_interest

        if note_inbound_interest(conversation, body or ""):
            if publish:
                from app.application.realtime.realtime_service import publish_conversation_updated

                publish_conversation_updated(tenant.id, conversation)
        try:
            from app.application.whatsapp.viral_pace_service import note_customer_inbound

            note_customer_inbound(tenant.id)
        except Exception:
            log.debug("Ritmo viral no registrado tenant=%s", tenant.id, exc_info=True)
        try:
            from app.application.conversations.reservation_notify_service import (
                maybe_notify_reservation_data,
            )

            maybe_notify_reservation_data(
                db, tenant=tenant, conversation=conversation, message=message
            )
        except Exception:
            log.exception("Aviso de datos de reserva falló conv=%s", conversation.id)

    from app.application.conversations.contact_resolver_service import repair_duplicates_for_contact
    from app.application.chatwoot.chatwoot_service import chatwoot_sync_mode

    if not chatwoot_sync_mode():
        repair_duplicates_for_contact(
            db,
            tenant_id=tenant.id,
            whatsapp_connection_id=whatsapp_connection_id,
            phone=phone,
            lid_jid=contact_jid,
            instance_name=inst,
            owner_names=owner_names,
            push_name=push_name,
        )

    return message


def _find_recent_outbound_echo(
    db: Session,
    *,
    tenant_id: UUID,
    whatsapp_connection_id: UUID,
    body: str,
    contact_phone: str,
    contact_jid: str = "",
    evolution_message_id: str = "",
    owner_names: Optional[set[str]] = None,
    window_seconds: int = 120,
) -> Optional[Conversation]:
    """Evita chat duplicado cuando el webhook llega sin evolution_message_id."""
    from datetime import timedelta

    normalized = body.strip()
    if not normalized:
        return None

    since = datetime.now(timezone.utc) - timedelta(seconds=window_seconds)
    rows = (
        db.query(Message)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .filter(
            Message.tenant_id == tenant_id,
            Message.direction == MessageDirection.OUT.value,
            Message.body == normalized,
            Message.created_at >= since,
            Conversation.whatsapp_connection_id == whatsapp_connection_id,
        )
        .order_by(Message.created_at.desc())
        .limit(8)
        .all()
    )
    for row in rows:
        conv = row.conversation
        if contact_jid and conv.contact_jid == contact_jid:
            return conv
        if contact_phone and is_valid_whatsapp_phone(contact_phone):
            if normalize_phone(conv.contact_phone) == normalize_phone(contact_phone):
                return conv
        if contact_jid and is_lid_placeholder(conv.contact_phone):
            if lid_jid_from_lid_phone(conv.contact_phone) == contact_jid:
                return conv

    return None


def save_outbound_from_phone(
    db: Session,
    *,
    tenant: Tenant,
    evolution_message_id: str,
    remote_jid: str,
    body: str,
    message_key: Optional[dict] = None,
    lid_jid: str = "",
    whatsapp_connection_id: Optional[UUID] = None,
    instance_name: str = "",
    publish: bool = True,
    created_at: Optional[datetime] = None,
    quoted_id: str = "",
    quoted_body: str = "",
    pause_ai: bool = True,
) -> Optional[Message]:
    """Sincroniza mensajes enviados desde el celular (fromMe=true)."""
    if not body.strip() or whatsapp_connection_id is None:
        return None

    from app.application.conversations.contact_resolver_service import (
        resolve_canonical_conversation,
    )
    from app.application.whatsapp.whatsapp_status import build_owner_display_names

    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == tenant.id)
        .first()
    )
    owner_names = build_owner_display_names(session)
    inst = instance_name or (session.instance_name if session else "")

    # El panel ya guardó el mensaje — no duplicar en otro chat por JID distinto.
    if evolution_message_id:
        existing = (
            db.query(Message)
            .filter(
                Message.tenant_id == tenant.id,
                Message.evolution_message_id == evolution_message_id,
            )
            .first()
        )
        if existing:
            if publish:
                from app.application.realtime.realtime_service import (
                    publish_conversation_updated,
                    publish_message_event,
                )

                conv = (
                    db.query(Conversation)
                    .filter(Conversation.id == existing.conversation_id)
                    .first()
                )
                if conv is not None:
                    bump_conversation_last_message_at(conv, existing.created_at)
                    db.flush()
                    publish_message_event(
                        tenant, conv, existing, event_type="message.out"
                    )
                    publish_conversation_updated(tenant.id, conv)
            return existing

    conversation, phone, contact_jid = resolve_canonical_conversation(
        db,
        tenant_id=tenant.id,
        whatsapp_connection_id=whatsapp_connection_id,
        remote_jid=remote_jid,
        lid_jid=lid_jid,
        message_key=message_key,
        instance_name=inst,
        owner_names=owner_names,
    )

    if conversation is None:
        conversation = _find_recent_outbound_echo(
            db,
            tenant_id=tenant.id,
            whatsapp_connection_id=whatsapp_connection_id,
            body=body,
            contact_phone=phone,
            contact_jid=contact_jid,
            evolution_message_id=evolution_message_id,
            owner_names=owner_names,
        )

    if conversation is None:
        conversation = get_or_create_conversation(
            db,
            tenant_id=tenant.id,
            contact_phone=phone or f"lid:{contact_jid.split('@')[0]}",
            contact_jid=contact_jid,
            whatsapp_connection_id=whatsapp_connection_id,
            instance_name=inst,
        )
    else:
        verified_lid, verified_phone = pair_lid_phone_from_message_key(message_key)
        safe_jid = conversation.contact_jid or ""
        if verified_lid and verified_phone:
            safe_jid = verified_lid
        elif contact_jid and (
            conversation.contact_jid == contact_jid
            or is_lid_placeholder(conversation.contact_phone)
        ):
            safe_jid = contact_jid
        apply_identity_to_conversation(
            conversation,
            contact_phone=verified_phone or phone,
            contact_name="",
            contact_jid=safe_jid,
        )
        if verified_lid and verified_phone:
            from app.application.conversations.contact_resolver_service import (
                record_contact_link,
            )

            record_contact_link(
                db,
                tenant_id=tenant.id,
                whatsapp_connection_id=whatsapp_connection_id,
                lid_jid=verified_lid,
                phone_e164=verified_phone,
                verified=True,
            )

    message = _save_message(
        db,
        tenant=tenant,
        conversation=conversation,
        direction=MessageDirection.OUT.value,
        source=MessageSource.AGENT.value,
        body=body,
        status=MessageStatus.SENT.value,
        evolution_message_id=evolution_message_id,
        increment_unread=False,
        created_at=created_at,
        publish=False,
        quoted_id=quoted_id,
        quoted_body=quoted_body,
    )

    # Celular ya no fuerza manual; solo la app. Se deja el hook por compatibilidad.
    if pause_ai:
        from app.application.ai.ai_service import pause_ai_on_phone_outbound

        pause_ai_on_phone_outbound(db, tenant=tenant, conversation=conversation, body=body)

    if publish:
        db.refresh(message)
        conv = (
            db.query(Conversation)
            .filter(Conversation.id == message.conversation_id)
            .first()
        )
        if conv is not None:
            from app.application.realtime.realtime_service import (
                publish_conversation_updated,
                publish_message_event,
            )

            publish_message_event(tenant, conv, message, event_type="message.out")
            publish_conversation_updated(tenant.id, conv)

    from app.application.conversations.contact_resolver_service import repair_duplicates_for_contact
    from app.application.chatwoot.chatwoot_service import chatwoot_sync_mode

    if not chatwoot_sync_mode():
        repair_duplicates_for_contact(
            db,
            tenant_id=tenant.id,
            whatsapp_connection_id=whatsapp_connection_id,
            phone=phone,
            lid_jid=contact_jid,
            instance_name=inst,
            owner_names=owner_names,
            push_name="",
        )

    return message


def import_evolution_chat_or_contact(
    db: Session,
    *,
    tenant: Tenant,
    record: dict,
    whatsapp_connection_id: Optional[UUID] = None,
    instance_name: str = "",
) -> Optional[Conversation]:
    if whatsapp_connection_id is None:
        return None

    # contacts.set/upsert usa "id"; chats.set usa "remoteJid"
    remote_jid = str(record.get("remoteJid") or record.get("id") or "")
    if not remote_jid or remote_jid.endswith("@g.us"):
        return None

    # Para @lid, intentar resolver el JID de teléfono desde el campo "lid" o similar
    lid_jid = ""
    if remote_jid.endswith("@lid"):
        lid_jid = remote_jid
        # Buscar JID de teléfono alternativo
        alt = str(record.get("jid") or record.get("phoneJid") or "")
        if alt and not alt.endswith("@lid"):
            remote_jid = alt
    elif record.get("lid"):
        lid_jid = str(record["lid"])

    phone = resolve_contact_phone(remote_jid)
    if not phone and lid_jid:
        contact_jid = lid_jid
        phone = f"lid:{lid_jid.split('@')[0]}"
    else:
        contact_jid = lid_jid or (remote_jid if remote_jid.endswith("@lid") else "")

    if not phone:
        return None

    # "name" = agenda del celular; "notify"/"pushName" = nombre de perfil WhatsApp
    last_msg = record.get("lastMessage") if isinstance(record.get("lastMessage"), dict) else {}
    # WhatsApp profile names take priority over phone book "name".
    # "name" = what the user typed in contacts (unreliable for @lid identity).
    # "pushName"/"verifiedName"/"notify" = what WhatsApp itself reports (reliable).
    name = (
        record.get("pushName")
        or record.get("verifiedName")
        or record.get("notify")
        or last_msg.get("pushName")
        or record.get("name")
        or ""
    )
    from app.domain.entities import WhatsAppSession
    from app.application.whatsapp.whatsapp_status import build_owner_display_names
    from app.shared.core.phone import is_owner_display_name

    wa_session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == tenant.id)
        .first()
    )
    owner_names = build_owner_display_names(wa_session)
    if owner_names and is_owner_display_name(str(name), owner_names):
        name = ""
    archived_raw = record.get("archived")
    conversation = get_or_create_conversation(
        db,
        tenant_id=tenant.id,
        contact_phone=phone,
        contact_name=str(name),
        contact_jid=contact_jid,
        whatsapp_connection_id=whatsapp_connection_id,
        instance_name=instance_name,
    )
    apply_identity_to_conversation(
        conversation,
        contact_phone=phone,
        contact_name=str(name),
        contact_jid=contact_jid,
        is_archived=bool(archived_raw) if archived_raw is not None else None,
    )

    if is_valid_whatsapp_phone(phone) and instance_name:
        from app.config import settings as app_settings
        from app.application.conversations.contact_resolver_service import record_contact_link
        from app.infrastructure.evolution.evolution_store import fetch_lid_jid_for_phone

        if app_settings.evolution_database_url:
            discovered_lid = fetch_lid_jid_for_phone(
                app_settings.evolution_database_url, instance_name, phone
            )
            if discovered_lid:
                record_contact_link(
                    db,
                    tenant_id=tenant.id,
                    whatsapp_connection_id=whatsapp_connection_id,
                    lid_jid=discovered_lid,
                    phone_e164=normalize_phone(phone),
                    verified=False,
                )
                if not contact_jid:
                    apply_identity_to_conversation(
                        conversation,
                        contact_phone=phone,
                        contact_name=str(name),
                        contact_jid=discovered_lid,
                    )

    ts_raw = (
        record.get("lastMessageTimestamp")
        or record.get("conversationTimestamp")
        or record.get("updatedAt")
    )
    if ts_raw is not None:
        try:
            from datetime import datetime, timezone

            ts = datetime.fromtimestamp(int(ts_raw), tz=timezone.utc)
            # No inventar actividad reciente: last_message_at solo si ya hay mensajes.
            from sqlalchemy import func as sa_func
            from app.domain.entities import Message

            msg_count = (
                db.query(sa_func.count(Message.id))
                .filter(Message.conversation_id == conversation.id)
                .scalar()
                or 0
            )
            if msg_count > 0 and (not conversation.last_message_at or ts > conversation.last_message_at):
                conversation.last_message_at = ts
        except (TypeError, ValueError, OSError):
            pass
    from app.application.realtime.realtime_service import publish_conversation_updated

    publish_conversation_updated(tenant.id, conversation)
    return conversation


def import_messages_batch(
    db: Session,
    *,
    tenant: Tenant,
    data: Any,
    whatsapp_connection_id: Optional[UUID] = None,
) -> int:
    if whatsapp_connection_id is None:
        return 0
    imported = 0
    for item in parse_messages_upsert(data):
        if item.get("from_me"):
            msg = save_outbound_from_phone(
                db,
                tenant=tenant,
                evolution_message_id=item["message_id"],
                remote_jid=item["remote_jid"],
                body=item["body"],
                message_key=item.get("key") if isinstance(item.get("key"), dict) else None,
                lid_jid=item.get("lid_jid") or "",
                whatsapp_connection_id=whatsapp_connection_id,
                created_at=item.get("timestamp"),
                quoted_id=item.get("quoted_id") or "",
                quoted_body=item.get("quoted_body") or "",
            )
        else:
            msg = save_inbound_message(
                db,
                tenant=tenant,
                evolution_message_id=item["message_id"],
                remote_jid=item["remote_jid"],
                body=item["body"],
                push_name=item.get("push_name") or "",
                message_key=item.get("key") if isinstance(item.get("key"), dict) else None,
                lid_jid=item.get("lid_jid") or "",
                whatsapp_connection_id=whatsapp_connection_id,
                created_at=item.get("timestamp"),
                quoted_id=item.get("quoted_id") or "",
                quoted_body=item.get("quoted_body") or "",
            )
        if msg:
            imported += 1
    return imported


def parse_whatsapp_timestamp(raw: Any) -> Optional[datetime]:
    """`messageTimestamp` de WhatsApp (segundos; a veces string o Long protobuf `{low, high}`).

    Nunca en el futuro: un celular con la hora mal no puede dejar su chat fijo arriba."""
    if isinstance(raw, dict):
        raw = raw.get("low")
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    now = datetime.now(timezone.utc)
    return min(datetime.fromtimestamp(seconds, tz=timezone.utc), now)


def parse_messages_upsert(data: Any) -> list[dict]:
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("messages") or [data]
    else:
        return []

    parsed = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = item.get("key") or {}
        remote_jid = key.get("remoteJid") or ""
        remote_alt = key.get("remoteJidAlt") or ""
        lid_jid = ""
        phone_jid = ""
        if remote_jid.endswith("@lid"):
            lid_jid = remote_jid
            if remote_alt.endswith("@s.whatsapp.net"):
                phone_jid = remote_alt
        elif remote_jid.endswith("@s.whatsapp.net"):
            phone_jid = remote_jid
            if remote_alt.endswith("@lid"):
                lid_jid = remote_alt
        elif remote_alt.endswith("@lid"):
            lid_jid = remote_alt
            if remote_jid.endswith("@s.whatsapp.net"):
                phone_jid = remote_jid
        else:
            phone_jid = remote_jid or remote_alt
            lid_jid = remote_jid if remote_jid.endswith("@lid") else ""
        msg_id = key.get("id")
        body = _extract_message_body(item.get("message") or {})
        push_name = item.get("pushName") or ""
        from_me = bool(key.get("fromMe"))
        b64_data = item.get("base64") or ""
        msg_obj = item.get("message") or {}
        wrapped = msg_obj.get("documentWithCaptionMessage")
        if isinstance(wrapped, dict) and isinstance(wrapped.get("message"), dict):
            msg_obj = wrapped["message"]
        # Detectar mimetype desde el objeto de mensaje
        mimetype = ""
        for mtype in ("imageMessage", "videoMessage", "audioMessage", "stickerMessage", "documentMessage"):
            mdata = msg_obj.get(mtype)
            if isinstance(mdata, dict) and mdata.get("mimetype"):
                mimetype = mdata["mimetype"]
                break
        quoted_id, quoted_body = extract_quote(item)
        if (phone_jid or lid_jid) and msg_id:
            parsed.append(
                {
                    "remote_jid": phone_jid or lid_jid,
                    "lid_jid": lid_jid,
                    "message_id": str(msg_id),
                    "body": body or "[mensaje]",
                    "push_name": push_name,
                    "from_me": from_me,
                    "key": key,
                    "base64": b64_data,
                    "mimetype": mimetype,
                    "timestamp": parse_whatsapp_timestamp(item.get("messageTimestamp")),
                    "quoted_id": quoted_id,
                    "quoted_body": quoted_body,
                }
            )
    return parsed


def handle_connection_update(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    data: dict,
) -> None:
    from app.application.conversations.whatsapp_conversation_service import (
        needs_new_whatsapp_binding,
        should_ignore_stale_open_session,
        start_new_whatsapp_binding,
    )

    state = data.get("state") or data.get("status") or data.get("connection")
    if isinstance(state, dict):
        state = state.get("state")
    mapped = resolve_whatsapp_status(str(state or ""), data)
    owner = data.get("owner") or data.get("wuid")

    if should_ignore_stale_open_session(session, tenant, mapped):
        apply_session_status(session, tenant, WhatsAppStatus.DISCONNECTED.value)
        from app.application.realtime.realtime_service import publish_whatsapp_status

        publish_whatsapp_status(
            tenant.id,
            status=WhatsAppStatus.DISCONNECTED.value,
            qr_base64=None,
            phone_number=None,
        )
        db.flush()
        return

    from app.application.whatsapp.whatsapp_service import (
        LINK_REJECTED,
        enforce_whatsapp_phone_lock,
        is_rejected_link,
        record_link_rejection,
        set_link_error,
        store_pairing_code,
    )

    # Crítico: otro celular distinto al fijo → rechazo antes de borrar chats.
    if (
        enforce_whatsapp_phone_lock(
            db,
            tenant=tenant,
            session=session,
            mapped_status=mapped,
            owner_jid=str(owner) if owner else None,
        )
        is not None
    ):
        db.flush()
        return

    if needs_new_whatsapp_binding(
        session,
        mapped_status=mapped,
        owner_jid=str(owner) if owner else None,
    ):
        start_new_whatsapp_binding(
            db,
            tenant=tenant,
            session=session,
            instance_name=session.instance_name,
            owner_jid=str(owner) if owner else None,
        )
    else:
        from app.application.conversations.whatsapp_conversation_service import ensure_whatsapp_binding_ready

        ensure_whatsapp_binding_ready(
            db,
            tenant=tenant,
            session=session,
            owner_jid=str(owner) if owner else None,
        )

    link_error = None
    disconnect_code = classify_disconnect(data)[1]
    if mapped == WhatsAppStatus.CONNECTED.value:
        set_link_error(tenant.id, None)
    elif mapped == WhatsAppStatus.DISCONNECTED.value and is_rejected_link(session, disconnect_code):
        link_error = LINK_REJECTED
        set_link_error(tenant.id, link_error)
        try:
            details = record_link_rejection(db, tenant, session, disconnect_code)
        except Exception:
            log.exception("No se pudo registrar el rechazo de vinculación tenant=%s", tenant.id)
            details = {}
        store_pairing_code(tenant.id, None)
        log.warning(
            "WhatsApp rechazó la vinculación tenant=%s code=%s reason=%s account_type=%s",
            tenant.id,
            disconnect_code,
            details.get("reason"),
            details.get("account_type"),
        )

    apply_session_status(
        session,
        tenant,
        mapped,
        owner_jid=str(owner) if owner else None,
    )

    from app.application.realtime.realtime_service import publish_whatsapp_status

    publish_whatsapp_status(
        tenant.id,
        status=mapped,
        qr_base64=session.qr_base64,
        phone_number=session.phone_number,
        link_error=link_error,
    )
    if mapped == WhatsAppStatus.CONNECTED.value:
        try:
            from app.infrastructure.evolution.evolution_client import evolution_client

            evolution_client.set_settings(
                session.instance_name,
                {
                    "rejectCall": False,
                    "groupsIgnore": True,
                    "alwaysOnline": False,
                    "readMessages": False,
                    "readStatus": False,
                    "syncFullHistory": False,
                },
                timeout=5.0,
            )
        except Exception:
            log.debug("syncFullHistory al conectar omitido", exc_info=True)
    db.flush()


def handle_qrcode_update(db: Session, session: WhatsAppSession, tenant: Tenant, data: dict) -> None:
    qr = data.get("qrcode") if isinstance(data.get("qrcode"), dict) else data
    base64 = None
    if isinstance(qr, dict):
        base64 = qr.get("base64") or qr.get("code")
    elif isinstance(qr, str):
        base64 = qr
    if base64:
        from app.application.realtime.realtime_service import publish_whatsapp_status
        from app.application.whatsapp.whatsapp_service import extract_pairing_code, store_pairing_code

        pairing_code = extract_pairing_code(data)
        store_pairing_code(tenant.id, pairing_code)
        session.qr_base64 = base64
        session.qr_updated_at = datetime.now(timezone.utc)
        session.status = WhatsAppStatus.CONNECTING.value
        tenant.whatsapp_status = WhatsAppStatus.CONNECTING.value

        publish_whatsapp_status(
            tenant.id,
            status=WhatsAppStatus.CONNECTING.value,
            qr_base64=base64,
            phone_number=session.phone_number,
            pairing_code=pairing_code,
        )
        db.flush()


_STATUS_RANK = {
    MessageStatus.PENDING.value: 0,
    MessageStatus.FAILED.value: 0,
    MessageStatus.SENT.value: 1,
    MessageStatus.RECEIVED.value: 1,
    MessageStatus.DELIVERED.value: 2,
    MessageStatus.READ.value: 3,
}

_STATUS_MAP = {
    "ERROR": MessageStatus.FAILED.value,
    "FAILED": MessageStatus.FAILED.value,
    "PENDING": MessageStatus.PENDING.value,
    "SERVER_ACK": MessageStatus.SENT.value,
    "SENT": MessageStatus.SENT.value,
    "DELIVERY_ACK": MessageStatus.DELIVERED.value,
    "DELIVERED": MessageStatus.DELIVERED.value,
    "READ": MessageStatus.READ.value,
    "READ_ACK": MessageStatus.READ.value,
    "PLAYED": MessageStatus.READ.value,
    "0": MessageStatus.FAILED.value,
    "1": MessageStatus.SENT.value,
    "2": MessageStatus.DELIVERED.value,
    "3": MessageStatus.READ.value,
    "4": MessageStatus.READ.value,
    "5": MessageStatus.READ.value,
}


def extract_whatsapp_message_id(payload: object) -> Optional[str]:
    """Saca el id de WhatsApp de una respuesta de envío o de un acuse (Evolution o Cloud API)."""
    if not isinstance(payload, dict):
        return None
    candidates = [payload]
    nested = payload.get("data")
    if isinstance(nested, dict):
        candidates.append(nested)
    # Cloud API: {"messages":[{"id":"wamid...."}]}
    messages = payload.get("messages")
    if isinstance(messages, list) and messages:
        first = messages[0] if isinstance(messages[0], dict) else {}
        if first.get("id"):
            return str(first["id"])
    for item in candidates:
        key = item.get("key") if isinstance(item.get("key"), dict) else {}
        for raw in (key.get("id"), item.get("keyId"), item.get("messageId"), item.get("id")):
            if raw:
                return str(raw)
    return None


def _status_from_update(data: dict) -> Optional[str]:
    raw = data.get("status", data.get("ack"))
    update = data.get("update")
    if raw is None and isinstance(update, dict):
        raw = update.get("status", update.get("ack"))
    elif raw is None:
        raw = update
    if raw is None:
        return None
    if isinstance(raw, dict):
        raw = raw.get("status", raw.get("ack"))
    if raw is None:
        return None
    return _STATUS_MAP.get(str(raw).upper())


def _find_message_by_wa_id(db: Session, tenant_id: UUID, msg_id: str) -> Optional[Message]:
    raw = str(msg_id)
    message = (
        db.query(Message)
        .filter(Message.tenant_id == tenant_id, Message.evolution_message_id == raw)
        .first()
    )
    if message:
        return message
    stem = raw.split(":", 1)[0]
    if stem == raw or len(stem) < 10:
        return (
            db.query(Message)
            .filter(
                Message.tenant_id == tenant_id,
                Message.evolution_message_id.like(f"{raw}:%"),
            )
            .first()
        )
    return (
        db.query(Message)
        .filter(
            Message.tenant_id == tenant_id,
            or_(
                Message.evolution_message_id == stem,
                Message.evolution_message_id.like(f"{stem}:%"),
            ),
        )
        .first()
    )


def update_message_status(db: Session, tenant_id: UUID, data: dict) -> Optional[Message]:
    if isinstance(data, list):
        last = None
        for item in data:
            if isinstance(item, dict):
                last = update_message_status(db, tenant_id, item) or last
        return last
    if not isinstance(data, dict):
        return None
    msg_id = extract_whatsapp_message_id(data)
    mapped = _status_from_update(data)
    if not msg_id or not mapped:
        return None

    message = _find_message_by_wa_id(db, tenant_id, msg_id)
    if message is None:
        return None

    # Tras reconectar los acuses llegan desordenados: un "entregado" tardío no deshace un "leído".
    if _STATUS_RANK.get(mapped, 0) > _STATUS_RANK.get(message.status, 0):
        message.status = mapped
        db.flush()
        conversation = (
            db.query(Conversation).filter(Conversation.id == message.conversation_id).first()
        )
        tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
        if conversation is not None and tenant is not None:
            publish_message_event(
                tenant, conversation, message, event_type="message.updated"
            )
        return message
    return None
