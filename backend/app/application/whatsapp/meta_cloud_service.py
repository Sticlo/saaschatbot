"""Alta / baja de sesiones Meta Cloud API (por tenant)."""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.domain.entities import Tenant, WhatsAppSession
from app.domain.entities.enums import WhatsAppStatus
from app.infrastructure.meta.cloud_api_client import MetaCloudAPIError, meta_cloud_client
from app.shared.core import secret_box
from app.shared.core.phone import instance_name_for_tenant, normalize_phone

log = logging.getLogger(__name__)

PROVIDER_META = "meta"
PROVIDER_EVOLUTION = "evolution"


def is_meta_session(session: Optional[WhatsAppSession]) -> bool:
    if session is None:
        return False
    return (getattr(session, "provider", None) or "").strip().lower() == PROVIDER_META


def read_meta_access_token(session: WhatsAppSession) -> str:
    """Abre el token guardado. Acepta el texto plano anterior hasta que se vuelva a guardar."""
    raw = (session.meta_access_token or "").strip()
    if not raw:
        return ""
    opened = secret_box.decrypt(raw)
    if opened:
        return opened
    if raw.startswith("gAAAAA"):
        return ""
    return raw


def meta_creds(session: WhatsAppSession) -> tuple[str, str]:
    phone_number_id = (session.meta_phone_number_id or "").strip()
    token = read_meta_access_token(session)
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
    session.meta_access_token = secret_box.encrypt(access_token)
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
    if not (tenant.whatsapp_phone_lock or "").strip() and phone_e164:
        from app.application.whatsapp.whatsapp_service import lock_whatsapp_phone

        lock_whatsapp_phone(tenant, phone_e164)
    db.flush()
    log.info(
        "Meta Cloud conectado tenant=%s phone_number_id=%s phone=%s",
        tenant.id,
        phone_number_id,
        session.phone_number,
    )
    return session


def resolve_embedded_phone_number_id(
    *,
    waba_id: str,
    access_token: str,
    phone_number_id: str = "",
    preferred_phone: str = "",
) -> str:
    """Si Meta solo devolvió el WABA, toma el número de esa cuenta."""
    phone_number_id = (phone_number_id or "").strip()
    if phone_number_id:
        return phone_number_id
    rows = meta_cloud_client.list_waba_phone_numbers(waba_id=waba_id, access_token=access_token)
    if not rows:
        raise MetaCloudAPIError("Meta no devolvió el número de WhatsApp de esa cuenta")
    preferred = normalize_phone(preferred_phone) if preferred_phone else ""
    if preferred:
        for row in rows:
            shown = normalize_phone(str(row.get("display_phone_number") or ""))
            if shown and shown == preferred and row.get("id"):
                return str(row["id"])
    if len(rows) == 1 and rows[0].get("id"):
        return str(rows[0]["id"])
    raise MetaCloudAPIError("Esa cuenta de WhatsApp tiene varios números. Elige el del negocio.")


def phone_is_on_business_app(*, phone_number_id: str, access_token: str) -> bool:
    info = meta_cloud_client.get_phone_number(
        phone_number_id=phone_number_id,
        access_token=access_token,
    )
    return bool(info.get("is_on_biz_app"))


def start_coexistence_sync(session: WhatsAppSession, *, access_token: str) -> None:
    """Pide contactos e historial. Meta exige hacerlo dentro de las 24 horas del alta."""
    phone_number_id = (session.meta_phone_number_id or "").strip()
    if not phone_number_id or not (access_token or "").strip():
        return
    meta = dict(session.metadata_json or {})
    for sync_type, flag in (
        ("smb_app_state_sync", "coexistence_contacts_sync"),
        ("history", "coexistence_history_sync"),
    ):
        if meta.get(flag):
            continue
        try:
            result = meta_cloud_client.request_smb_app_sync(
                phone_number_id=phone_number_id,
                access_token=access_token,
                sync_type=sync_type,
            )
        except MetaCloudAPIError:
            log.exception(
                "No se pudo pedir sync de coexistencia phone_number_id=%s type=%s",
                phone_number_id,
                sync_type,
            )
            continue
        meta[flag] = str(result.get("request_id") or "requested")
    session.metadata_json = meta


def ensure_cloud_api_phone_registered(
    session: WhatsAppSession,
    *,
    access_token: str,
    coexistence: bool = False,
) -> None:
    """El alta estándar de Cloud API exige registrar el número. Coexistencia no pasa por aquí."""
    phone_number_id = (session.meta_phone_number_id or "").strip()
    if not phone_number_id or not (access_token or "").strip():
        raise MetaCloudAPIError("Faltan phone_number_id o access_token para registrar el número")
    if coexistence:
        return

    info = meta_cloud_client.get_phone_number(
        phone_number_id=phone_number_id,
        access_token=access_token,
    )
    if info.get("is_on_biz_app") or str(info.get("status") or "").strip().upper() == "CONNECTED":
        return

    meta = dict(session.metadata_json or {})
    pin = secret_box.decrypt(str(meta.get("meta_register_pin") or ""))
    if len(pin) != 6 or not pin.isdigit():
        pin = f"{secrets.randbelow(1_000_000):06d}"
    try:
        meta_cloud_client.register_phone_number(
            phone_number_id=phone_number_id,
            access_token=access_token,
            pin=pin,
        )
    except MetaCloudAPIError as exc:
        detail = str(exc).lower()
        if "already registered" in detail or "ya está registrado" in detail:
            return
        raise MetaCloudAPIError(
            "Meta no registró el número en la API oficial. Si ese número ya tiene un PIN de verificación en dos pasos, hay que usar ese PIN.",
            exc.status_code,
            exc.payload,
        ) from exc

    meta["meta_register_pin"] = secret_box.encrypt(pin)
    session.metadata_json = meta
    log.info("Número Cloud API registrado phone_number_id=%s", phone_number_id)


def disconnect_meta_cloud(db: Session, tenant: Tenant, session: WhatsAppSession) -> WhatsAppSession:
    """Marca desconectado y limpia token (el número sigue en Meta/WABA)."""
    session.meta_access_token = None
    session.status = WhatsAppStatus.DISCONNECTED.value
    session.last_disconnected_at = datetime.now(timezone.utc)
    session.qr_base64 = None
    tenant.whatsapp_status = WhatsAppStatus.DISCONNECTED.value
    db.flush()
    return session


def find_session_by_waba_id(db: Session, waba_id: str) -> Optional[WhatsAppSession]:
    wid = (waba_id or "").strip()
    if not wid:
        return None
    return (
        db.query(WhatsAppSession)
        .filter(
            WhatsAppSession.provider == PROVIDER_META,
            WhatsAppSession.meta_waba_id == wid,
        )
        .first()
    )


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
