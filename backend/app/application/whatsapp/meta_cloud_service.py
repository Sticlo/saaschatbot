"""Alta / baja de sesiones Meta Cloud API (por tenant)."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.domain.entities import Tenant, WhatsAppSession
from app.domain.entities.enums import WhatsAppStatus
from app.infrastructure.meta.cloud_api_client import MetaCloudAPIError, meta_cloud_client
from app.shared.core.phone import instance_name_for_tenant, normalize_phone

log = logging.getLogger(__name__)

PROVIDER_META = "meta"
PROVIDER_EVOLUTION = "evolution"


def is_meta_session(session: Optional[WhatsAppSession]) -> bool:
    if session is None:
        return False
    return (session.provider or "").strip().lower() == PROVIDER_META


def meta_creds(session: WhatsAppSession) -> tuple[str, str]:
    phone_number_id = (session.meta_phone_number_id or "").strip()
    token = (session.meta_access_token or "").strip()
    if not phone_number_id or not token:
        raise MetaCloudAPIError(
            "Esta sesión Meta no tiene phone_number_id o access_token configurados"
        )
    return phone_number_id, token


def connect_meta_cloud(
    db: Session,
    tenant: Tenant,
    *,
    phone_number_id: str,
    access_token: str,
    waba_id: str = "",
    display_phone: str = "",
) -> WhatsAppSession:
    """Vincula el tenant a Cloud API (sin QR). Valida el token contra Graph."""
    from app.application.whatsapp.whatsapp_service import get_or_create_session

    phone_number_id = (phone_number_id or "").strip()
    access_token = (access_token or "").strip()
    waba_id = (waba_id or "").strip()
    if not phone_number_id or not access_token:
        raise MetaCloudAPIError("Faltan phone_number_id o access_token")

    other = (
        db.query(WhatsAppSession)
        .filter(
            WhatsAppSession.meta_phone_number_id == phone_number_id,
            WhatsAppSession.tenant_id != tenant.id,
        )
        .first()
    )
    if other is not None:
        raise MetaCloudAPIError(
            "Ese phone_number_id ya está vinculado a otro negocio en Omitel"
        )

    info = meta_cloud_client.get_phone_number(
        phone_number_id=phone_number_id,
        access_token=access_token,
    )
    graph_phone = str(info.get("display_phone_number") or display_phone or "").strip()
    phone_e164 = normalize_phone(graph_phone) if graph_phone else ""

    lock = (getattr(tenant, "whatsapp_phone_lock", None) or "").strip()
    if lock and phone_e164 and phone_e164 != normalize_phone(lock):
        raise MetaCloudAPIError(
            f"El número de Meta ({phone_e164}) no coincide con el bloqueado del negocio ({lock})"
        )

    session = get_or_create_session(db, tenant)
    now = datetime.now(timezone.utc)
    if session.active_connection_id is None:
        session.active_connection_id = uuid.uuid4()
        session.connection_started_at = now

    session.provider = PROVIDER_META
    session.meta_phone_number_id = phone_number_id
    session.meta_access_token = access_token
    session.meta_waba_id = waba_id or session.meta_waba_id
    session.phone_number = phone_e164 or session.phone_number
    session.status = WhatsAppStatus.CONNECTED.value
    session.qr_base64 = None
    session.qr_updated_at = None
    session.last_connected_at = now
    session.last_disconnected_at = None
    if not session.instance_name:
        session.instance_name = instance_name_for_tenant(tenant.id)

    tenant.whatsapp_status = WhatsAppStatus.CONNECTED.value
    db.flush()
    log.info(
        "Meta Cloud conectado tenant=%s phone_number_id=%s phone=%s",
        tenant.id,
        phone_number_id,
        session.phone_number,
    )
    return session


def disconnect_meta_cloud(db: Session, tenant: Tenant, session: WhatsAppSession) -> WhatsAppSession:
    """Marca desconectado y limpia token (el número sigue en Meta/WABA)."""
    session.meta_access_token = None
    session.status = WhatsAppStatus.DISCONNECTED.value
    session.last_disconnected_at = datetime.now(timezone.utc)
    session.qr_base64 = None
    tenant.whatsapp_status = WhatsAppStatus.DISCONNECTED.value
    db.flush()
    return session


def find_session_by_phone_number_id(
    db: Session, phone_number_id: str
) -> Optional[WhatsAppSession]:
    pid = (phone_number_id or "").strip()
    if not pid:
        return None
    return (
        db.query(WhatsAppSession)
        .filter(
            WhatsAppSession.provider == PROVIDER_META,
            WhatsAppSession.meta_phone_number_id == pid,
        )
        .first()
    )
