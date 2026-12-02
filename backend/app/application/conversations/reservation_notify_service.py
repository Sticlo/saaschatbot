"""Cuando el cliente responde el formulario de reserva, avisa por correo al negocio."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.application.conversations.interest_alert_service import panel_chat_link
from app.application.platform.tenant_overrides import setting_override
from app.domain.entities import Conversation, Message, Tenant
from app.domain.entities.enums import MessageDirection
from app.infrastructure.cache.redis_client import get_redis
from app.shared.core.phone import resolve_display_name

log = logging.getLogger(__name__)

NOTIFY_TTL_SECONDS = 7 * 24 * 3600
ASK_LOOKBACK = timedelta(days=14)
MESSAGE_MAX_AGE = timedelta(minutes=30)

_ASK_MARKERS = (
    "para iniciar con tu reserva",
    "regalanos los siguientes datos",
    "regalamos los siguientes datos",
    "los siguientes datos:",
)

_FIELD_MARKERS = (
    "nombre completo",
    "cédula",
    "cedula",
    "número móvil",
    "numero movil",
    "móvil con wsp",
    "movil con wsp",
    "correo",
    "sede",
    "tipo de habitación",
    "tipo de habitacion",
    "fecha de hospedaje",
    "número de habitaciones",
    "numero de habitaciones",
    "huéspedes",
    "huespedes",
    "número de noches",
    "numero de noches",
    "por cual canal",
    "por qué canal",
    "por que canal",
)

_EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
_ID_RE = re.compile(r"\b\d{6,12}\b")


def looks_like_reservation_reply(text: str) -> bool:
    """Respuesta al formulario de reserva (labels rellenados o bloque denso de datos)."""
    raw = (text or "").strip()
    if len(raw) < 40:
        return False
    lower = raw.lower()
    hits = sum(1 for marker in _FIELD_MARKERS if marker in lower)
    if hits >= 3:
        return True
    if hits >= 2 and (_EMAIL_RE.search(raw) or _ID_RE.search(raw)):
        return True
    # A veces pegan solo valores sin todos los labels, pero con cédula + correo + varias líneas.
    if _EMAIL_RE.search(raw) and _ID_RE.search(raw) and raw.count("\n") >= 4:
        return True
    return False


def _asked_for_reservation_data(db: Session, conversation_id) -> bool:
    since = datetime.now(timezone.utc) - ASK_LOOKBACK
    rows = (
        db.query(Message.body)
        .filter(
            Message.conversation_id == conversation_id,
            Message.direction == MessageDirection.OUT.value,
            Message.created_at >= since,
        )
        .order_by(Message.created_at.desc())
        .limit(40)
        .all()
    )
    for (body,) in rows:
        lower = (body or "").lower()
        if any(marker in lower for marker in _ASK_MARKERS):
            return True
    return False


def _notify_key(conversation_id, message_id) -> str:
    return f"reservation_notify:{conversation_id}:{message_id}"


def reservation_notify_email(tenant: Tenant) -> str:
    return (setting_override(tenant, "reservation_notify_email") or "").strip().lower()


def maybe_notify_reservation_data(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
) -> bool:
    """True si se envió (o se encoló) el aviso por correo."""
    to_email = reservation_notify_email(tenant)
    if not to_email or "@" not in to_email:
        return False
    body = (message.body or "").strip()
    if not looks_like_reservation_reply(body):
        return False
    created = message.created_at or datetime.now(timezone.utc)
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if created < datetime.now(timezone.utc) - MESSAGE_MAX_AGE:
        return False
    if not _asked_for_reservation_data(db, conversation.id):
        return False
    try:
        if not get_redis().set(_notify_key(conversation.id, message.id), "1", nx=True, ex=NOTIFY_TTL_SECONDS):
            return False
    except Exception:
        log.warning("Redis no disponible para dedupe de aviso de reserva conv=%s", conversation.id)

    contact = resolve_display_name(
        conversation.contact_name,
        conversation.contact_phone,
        contact_jid=conversation.contact_jid or "",
    )
    chat_url = panel_chat_link(conversation.id)
    subject = f"Datos de reserva — {tenant.business_name}: {contact}"
    text = (
        f"Un cliente envió los datos de reserva en {tenant.business_name}.\n\n"
        f"Contacto: {contact}\n"
        f"Teléfono / chat: {conversation.contact_phone}\n"
        f"Abrir chat: {chat_url}\n\n"
        f"Mensaje:\n{body[:4000]}\n"
    )
    try:
        from app.infrastructure.email.email_service import send_ops_alert_email

        send_ops_alert_email(to_email=to_email, subject=subject, text=text)
    except Exception:
        log.exception(
            "No se pudo avisar reserva por correo a %s conv=%s",
            to_email,
            conversation.id,
        )
        try:
            get_redis().delete(_notify_key(conversation.id, message.id))
        except Exception:
            pass
        return False
    log.info("Aviso de datos de reserva enviado a %s conv=%s", to_email, conversation.id)
    return True
