"""Traduce webhooks de WhatsApp Cloud API → save_inbound_message / update status / IA."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from app.application.ai.ai_queue_service import flush_pending_ai_replies
from app.application.messaging.message_service import save_inbound_message, update_message_status
from app.application.whatsapp.meta_cloud_service import find_session_by_phone_number_id
from app.domain.entities import Tenant
from app.domain.entities.enums import WhatsAppStatus
from app.infrastructure.persistence.database import SessionLocal
from app.shared.core.phone import normalize_phone

log = logging.getLogger(__name__)


def _ts_to_dt(raw: Any) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(raw), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def _message_body(msg: dict) -> str:
    mtype = str(msg.get("type") or "")
    if mtype == "text":
        text = msg.get("text") if isinstance(msg.get("text"), dict) else {}
        return str(text.get("body") or "").strip()
    if mtype == "button":
        button = msg.get("button") if isinstance(msg.get("button"), dict) else {}
        return str(button.get("text") or button.get("payload") or "").strip()
    if mtype == "interactive":
        interactive = msg.get("interactive") if isinstance(msg.get("interactive"), dict) else {}
        for key in ("button_reply", "list_reply"):
            reply = interactive.get(key) if isinstance(interactive.get(key), dict) else {}
            title = str(reply.get("title") or reply.get("id") or "").strip()
            if title:
                return title
    if mtype == "image":
        image = msg.get("image") if isinstance(msg.get("image"), dict) else {}
        cap = str(image.get("caption") or "").strip()
        return cap or "[imagen]"
    if mtype == "audio":
        return "[nota de voz]"
    if mtype == "document":
        doc = msg.get("document") if isinstance(msg.get("document"), dict) else {}
        name = str(doc.get("filename") or "").strip()
        cap = str(doc.get("caption") or "").strip()
        if cap:
            return cap
        return f"[documento{': ' + name if name else ''}]"
    if mtype == "video":
        video = msg.get("video") if isinstance(msg.get("video"), dict) else {}
        return str(video.get("caption") or "").strip() or "[video]"
    if mtype == "sticker":
        return "[sticker]"
    if mtype == "location":
        loc = msg.get("location") if isinstance(msg.get("location"), dict) else {}
        name = str(loc.get("name") or loc.get("address") or "").strip()
        return name or "[ubicación]"
    if mtype == "contacts":
        return "[contacto]"
    if mtype == "reaction":
        reaction = msg.get("reaction") if isinstance(msg.get("reaction"), dict) else {}
        emoji = str(reaction.get("emoji") or "").strip()
        return emoji or "[reacción]"
    return f"[{mtype or 'mensaje'}]" if mtype else ""


def _contact_name(value: dict, wa_id: str) -> str:
    contacts = value.get("contacts") if isinstance(value.get("contacts"), list) else []
    for c in contacts:
        if not isinstance(c, dict):
            continue
        if str(c.get("wa_id") or "") == wa_id:
            profile = c.get("profile") if isinstance(c.get("profile"), dict) else {}
            return str(profile.get("name") or "").strip()
    if contacts and isinstance(contacts[0], dict):
        profile = contacts[0].get("profile") if isinstance(contacts[0].get("profile"), dict) else {}
        return str(profile.get("name") or "").strip()
    return ""


def _quoted_id(msg: dict) -> str:
    context = msg.get("context") if isinstance(msg.get("context"), dict) else {}
    return str(context.get("id") or "").strip()


def process_meta_webhook_payload(payload: dict) -> dict:
    """Procesa un POST de Cloud API. Idempotente por wamid."""
    if not isinstance(payload, dict):
        return {"ok": False, "reason": "invalid_payload"}

    entries = payload.get("entry") if isinstance(payload.get("entry"), list) else []
    processed = 0
    statuses = 0
    pending_ai: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID]] = []

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        changes = entry.get("changes") if isinstance(entry.get("changes"), list) else []
        for change in changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value") if isinstance(change.get("value"), dict) else {}
            metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
            phone_number_id = str(metadata.get("phone_number_id") or "").strip()
            if not phone_number_id:
                continue

            db = SessionLocal()
            try:
                session = find_session_by_phone_number_id(db, phone_number_id)
                if session is None:
                    log.warning("Webhook Meta sin sesión phone_number_id=%s", phone_number_id)
                    continue
                tenant = db.query(Tenant).filter(Tenant.id == session.tenant_id).first()
                if tenant is None:
                    continue
                if session.status != WhatsAppStatus.CONNECTED.value:
                    session.status = WhatsAppStatus.CONNECTED.value
                    tenant.whatsapp_status = WhatsAppStatus.CONNECTED.value
                if session.active_connection_id is None:
                    session.active_connection_id = uuid.uuid4()
                    session.connection_started_at = datetime.now(timezone.utc)
                    db.flush()

                for st in value.get("statuses") or []:
                    if not isinstance(st, dict):
                        continue
                    wamid = str(st.get("id") or "").strip()
                    status_name = str(st.get("status") or "").strip().lower()
                    if not wamid or not status_name:
                        continue
                    # Adaptamos al extractor Evolution-like
                    update_message_status(
                        db,
                        tenant.id,
                        {"key": {"id": wamid}, "status": status_name},
                    )
                    statuses += 1

                for msg in value.get("messages") or []:
                    if not isinstance(msg, dict):
                        continue
                    wamid = str(msg.get("id") or "").strip()
                    wa_from = str(msg.get("from") or "").strip()
                    body = _message_body(msg)
                    if not wamid or not wa_from or not body:
                        continue
                    phone = normalize_phone(wa_from)
                    remote_jid = f"{wa_from}@s.whatsapp.net"
                    push_name = _contact_name(value, wa_from)
                    quoted = _quoted_id(msg)
                    try:
                        saved = save_inbound_message(
                            db,
                            tenant=tenant,
                            evolution_message_id=wamid,
                            remote_jid=remote_jid,
                            body=body,
                            push_name=push_name,
                            message_key={"id": wamid, "remoteJid": remote_jid, "fromMe": False},
                            whatsapp_connection_id=session.active_connection_id,
                            instance_name=session.instance_name,
                            publish=True,
                            created_at=_ts_to_dt(msg.get("timestamp")),
                            live=True,
                            quoted_id=quoted,
                        )
                    except Exception:
                        db.rollback()
                        log.exception(
                            "Error guardando inbound Meta tenant=%s wamid=%s",
                            tenant.id,
                            wamid,
                        )
                        continue
                    processed += 1
                    if saved is not None:
                        pending_ai.append((tenant.id, saved.conversation_id, saved.id))

                db.commit()
            except Exception:
                db.rollback()
                log.exception("Error procesando cambio Meta phone_number_id=%s", phone_number_id)
            finally:
                db.close()

    if pending_ai:
        flush_pending_ai_replies(pending_ai)

    return {"ok": True, "messages": processed, "statuses": statuses}
