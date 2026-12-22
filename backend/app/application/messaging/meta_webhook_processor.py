"""Traduce webhooks de WhatsApp Cloud API → save_inbound_message / update status / IA."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from app.application.ai.ai_queue_service import flush_pending_ai_replies
from app.application.messaging.message_service import (
    save_inbound_message,
    save_outbound_from_phone,
    update_message_status,
)
from app.application.whatsapp.meta_cloud_service import (
    find_session_by_phone_number_id,
    find_session_by_waba_id,
)
from sqlalchemy.exc import IntegrityError

from app.domain.entities import Conversation, Tenant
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


def _digits(raw: Any) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit())


def _history_declined(value: dict) -> bool:
    history = value.get("history") if isinstance(value.get("history"), list) else []
    for chunk in history:
        if not isinstance(chunk, dict):
            continue
        errors = chunk.get("errors") if isinstance(chunk.get("errors"), list) else []
        for err in errors:
            if isinstance(err, dict) and str(err.get("code") or "") == "2593109":
                return True
    errors = value.get("errors") if isinstance(value.get("errors"), list) else []
    return any(isinstance(err, dict) and str(err.get("code") or "") == "2593109" for err in errors)


def _apply_contact_sync(db, tenant: Tenant, session, value: dict) -> int:
    updated = 0
    rows = value.get("state_sync") if isinstance(value.get("state_sync"), list) else []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("type") or "") != "contact":
            continue
        if str(row.get("action") or "") == "remove":
            continue
        contact = row.get("contact") if isinstance(row.get("contact"), dict) else {}
        phone = normalize_phone(str(contact.get("phone_number") or ""))
        name = str(contact.get("full_name") or contact.get("first_name") or "").strip()
        if not phone or not name:
            continue
        conversations = (
            db.query(Conversation)
            .filter(
                Conversation.tenant_id == tenant.id,
                Conversation.contact_phone == phone,
            )
            .all()
        )
        for conversation in conversations:
            if conversation.contact_name != name:
                conversation.contact_name = name
                updated += 1
    if updated:
        db.flush()
    return updated


def _save_history(db, tenant: Tenant, session, value: dict) -> int:
    """Guarda el historial compartido. No dispara la IA: son mensajes que ya pasaron."""
    if _history_declined(value):
        meta = dict(session.metadata_json or {})
        meta["coexistence_history_declined"] = True
        session.metadata_json = meta
        return 0
    saved_count = 0
    business = _digits((value.get("metadata") or {}).get("display_phone_number"))
    chunks = value.get("history") if isinstance(value.get("history"), list) else []
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        threads = chunk.get("threads") if isinstance(chunk.get("threads"), list) else []
        for thread in threads:
            if not isinstance(thread, dict):
                continue
            context = thread.get("context") if isinstance(thread.get("context"), dict) else {}
            customer = str(thread.get("id") or context.get("wa_id") or "").strip()
            if not customer:
                continue
            remote_jid = f"{customer}@s.whatsapp.net"
            for msg in thread.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                wamid = str(msg.get("id") or "").strip()
                body = _message_body(msg)
                if not wamid or not body:
                    continue
                from_digits = _digits(msg.get("from"))
                customer_digits = _digits(customer)
                sent_by_business = bool(from_digits) and (
                    (bool(business) and from_digits == business)
                    or (bool(customer_digits) and from_digits != customer_digits)
                )
                try:
                    if sent_by_business:
                        save_outbound_from_phone(
                            db,
                            tenant=tenant,
                            evolution_message_id=wamid,
                            remote_jid=remote_jid,
                            body=body,
                            message_key={"id": wamid, "remoteJid": remote_jid, "fromMe": True},
                            whatsapp_connection_id=session.active_connection_id,
                            instance_name=session.instance_name,
                            publish=False,
                            created_at=_ts_to_dt(msg.get("timestamp")),
                            pause_ai=False,
                        )
                    else:
                        save_inbound_message(
                            db,
                            tenant=tenant,
                            evolution_message_id=wamid,
                            remote_jid=remote_jid,
                            body=body,
                            message_key={"id": wamid, "remoteJid": remote_jid, "fromMe": False},
                            whatsapp_connection_id=session.active_connection_id,
                            instance_name=session.instance_name,
                            publish=False,
                            created_at=_ts_to_dt(msg.get("timestamp")),
                            live=False,
                        )
                    saved_count += 1
                except Exception:
                    db.rollback()
                    log.exception("Error guardando historial Meta tenant=%s wamid=%s", tenant.id, wamid)
    progress_values = [
        (chunk.get("metadata") or {}).get("progress")
        for chunk in chunks
        if isinstance(chunk, dict)
    ]
    if any(str(item) == "100" for item in progress_values):
        meta = dict(session.metadata_json or {})
        meta["coexistence_history_complete"] = True
        session.metadata_json = meta
    return saved_count


def _save_echoes(db, tenant: Tenant, session, value: dict) -> int:
    saved_count = 0
    for msg in value.get("message_echoes") or []:
        if not isinstance(msg, dict):
            continue
        wamid = str(msg.get("id") or "").strip()
        customer = str(msg.get("to") or "").strip()
        body = _message_body(msg)
        if not wamid or not customer or not body:
            continue
        remote_jid = f"{customer}@s.whatsapp.net"
        try:
            save_outbound_from_phone(
                db,
                tenant=tenant,
                evolution_message_id=wamid,
                remote_jid=remote_jid,
                body=body,
                message_key={"id": wamid, "remoteJid": remote_jid, "fromMe": True},
                whatsapp_connection_id=session.active_connection_id,
                instance_name=session.instance_name,
                publish=True,
                created_at=_ts_to_dt(msg.get("timestamp")),
            )
            saved_count += 1
        except Exception:
            db.rollback()
            log.exception("Error guardando eco de WhatsApp Business tenant=%s wamid=%s", tenant.id, wamid)
    return saved_count


def _mark_partner_removed(db, entry: dict, value: dict) -> bool:
    event = str(value.get("event") or "").strip().upper()
    if event not in {"PARTNER_REMOVED", "ACCOUNT_OFFBOARDED"}:
        return False
    info = value.get("waba_info") if isinstance(value.get("waba_info"), dict) else {}
    waba_id = str(info.get("waba_id") or entry.get("id") or "").strip()
    session = find_session_by_waba_id(db, waba_id)
    if session is None:
        return False
    tenant = db.query(Tenant).filter(Tenant.id == session.tenant_id).first()
    session.status = WhatsAppStatus.DISCONNECTED.value
    session.meta_access_token = None
    session.last_disconnected_at = datetime.now(timezone.utc)
    if tenant is not None:
        tenant.whatsapp_status = WhatsAppStatus.DISCONNECTED.value
    db.flush()
    return True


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
            field = str(change.get("field") or "").strip()
            metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
            phone_number_id = str(metadata.get("phone_number_id") or "").strip()
            if field == "account_update" or (not phone_number_id and value.get("event")):
                db = SessionLocal()
                try:
                    if _mark_partner_removed(db, entry, value):
                        db.commit()
                        processed += 1
                    else:
                        db.rollback()
                except Exception:
                    db.rollback()
                    log.exception("Error procesando account_update de Meta")
                finally:
                    db.close()
                continue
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

                if field == "history" or value.get("history"):
                    processed += _save_history(db, tenant, session, value)
                if field == "smb_app_state_sync" or value.get("state_sync"):
                    processed += _apply_contact_sync(db, tenant, session, value)
                if field == "smb_message_echoes" or value.get("message_echoes"):
                    processed += _save_echoes(db, tenant, session, value)

                history_media = field == "history"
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
                            publish=not history_media,
                            created_at=_ts_to_dt(msg.get("timestamp")),
                            live=not history_media,
                            quoted_id=quoted,
                            ad_referral=msg.get("referral") if isinstance(msg.get("referral"), dict) else None,
                        )
                    except IntegrityError:
                        db.rollback()
                        log.info(
                            "Webhook Meta repetido tenant=%s wamid=%s",
                            tenant.id,
                            wamid,
                        )
                        continue
                    except Exception:
                        db.rollback()
                        log.exception(
                            "Error guardando inbound Meta tenant=%s wamid=%s",
                            tenant.id,
                            wamid,
                        )
                        continue
                    processed += 1
                    if saved is not None and not history_media:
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
