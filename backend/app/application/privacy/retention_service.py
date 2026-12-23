"""Borrado de un chat y cierre de cuenta al plazo de la política (30 días)."""

from __future__ import annotations

import logging
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from app.application.messaging.media_cache import media_root
from app.domain.entities import (
    AiReplyEvent,
    Conversation,
    Message,
    Subscription,
    Tenant,
    User,
    WhatsAppContactLink,
    WhatsAppSession,
)
from app.domain.entities.enums import SubscriptionStatus

log = logging.getLogger(__name__)

ACCOUNT_DELETION_DAYS = 30
CHAT_MEDIA_RETENTION_DAYS = 90
_ANON_SLUG_PREFIX = "deleted-"


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def delete_conversation_data(db: Session, *, tenant_id: uuid.UUID, conversation_id: uuid.UUID) -> bool:
    """Borra un chat de este negocio: mensajes, vínculo del contacto y archivos de media."""
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == tenant_id)
        .first()
    )
    if conversation is None:
        return False

    message_ids = [
        row[0]
        for row in db.query(Message.evolution_message_id)
        .filter(Message.conversation_id == conversation.id, Message.tenant_id == tenant_id)
        .all()
        if row[0]
    ]
    db.query(Message).filter(
        Message.conversation_id == conversation.id,
        Message.tenant_id == tenant_id,
    ).delete(synchronize_session=False)

    phone = (conversation.contact_phone or "").strip()
    if phone:
        db.query(WhatsAppContactLink).filter(
            WhatsAppContactLink.tenant_id == tenant_id,
            WhatsAppContactLink.phone_e164 == phone,
        ).delete(synchronize_session=False)
        db.query(AiReplyEvent).filter(
            AiReplyEvent.tenant_id == tenant_id,
            AiReplyEvent.contact_key == phone,
        ).update({AiReplyEvent.contact_key: "deleted"}, synchronize_session=False)

    db.delete(conversation)
    db.flush()
    _delete_media_files(tenant_id, message_ids)
    log.info("Chat borrado tenant=%s conv=%s", tenant_id, conversation_id)
    return True


def _delete_media_files(tenant_id: uuid.UUID, message_ids: list[str]) -> None:
    folder = media_root() / str(tenant_id)
    if not folder.is_dir():
        return
    stems = {"".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in mid) for mid in message_ids}
    for path in folder.iterdir():
        if path.is_file() and path.stem in stems:
            try:
                path.unlink()
            except OSError:
                log.warning("No se pudo borrar media %s", path.name, exc_info=True)


def purge_expired_chat_media(now: Optional[datetime] = None) -> int:
    """Borra audios, fotos y documentos de chat con más de 90 días."""
    root = media_root()
    if not root.is_dir():
        return 0
    cutoff = (now or datetime.now(timezone.utc)).timestamp() - CHAT_MEDIA_RETENTION_DAYS * 86400
    removed = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            log.warning("No se pudo purgar media %s", path, exc_info=True)
    if removed:
        log.info("Media de chat purgada: %s archivos", removed)
    return removed


def _closure_started_at(subscription: Subscription) -> Optional[datetime]:
    if subscription.cancelled_at is None:
        return None
    started = _aware(subscription.cancelled_at)
    if subscription.current_period_end is not None:
        ended = _aware(subscription.current_period_end)
        if ended > started:
            started = ended
    return started


def anonymize_closed_accounts(db: Session, now: Optional[datetime] = None) -> int:
    """A los 30 días del cierre, borra chats y deja la cuenta sin datos personales."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=ACCOUNT_DELETION_DAYS)
    rows = (
        db.query(Subscription, Tenant)
        .join(Tenant, Tenant.id == Subscription.tenant_id)
        .filter(
            Subscription.cancelled_at.isnot(None),
            Subscription.status == SubscriptionStatus.CANCELLED.value,
            Tenant.is_active.is_(True),
        )
        .all()
    )
    done = 0
    for subscription, tenant in rows:
        started = _closure_started_at(subscription)
        if started is None or started > cutoff:
            continue
        if tenant.slug.startswith(_ANON_SLUG_PREFIX):
            continue
        _anonymize_tenant(db, tenant)
        done += 1
    if done:
        db.commit()
        log.info("Cuentas anonimizadas a los %s días: %s", ACCOUNT_DELETION_DAYS, done)
    else:
        # La consulta abre una transacción: hay que soltarla aunque no haya nada que cerrar.
        db.rollback()
    return done


def _anonymize_tenant(db: Session, tenant: Tenant) -> None:
    conv_ids = [row[0] for row in db.query(Conversation.id).filter(Conversation.tenant_id == tenant.id).all()]
    for conv_id in conv_ids:
        delete_conversation_data(db, tenant_id=tenant.id, conversation_id=conv_id)

    folder = media_root() / str(tenant.id)
    if folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)

    session = db.query(WhatsAppSession).filter(WhatsAppSession.tenant_id == tenant.id).first()
    if session is not None:
        session.meta_access_token = None
        session.phone_number = None
        session.qr_base64 = None

    for user in db.query(User).filter(User.tenant_id == tenant.id).all():
        user.email = f"deleted-{user.id}@anon.invalid"
        user.full_name = "Cuenta eliminada"
        user.hashed_password = None
        user.oauth_provider = None
        user.oauth_subject = None
        user.is_active = False

    tenant.business_name = "Cuenta eliminada"
    tenant.slug = f"{_ANON_SLUG_PREFIX}{tenant.id}"
    tenant.lead_phone = None
    tenant.whatsapp_phone_lock = None
    tenant.is_active = False
    tenant.ai_global_enabled = False
