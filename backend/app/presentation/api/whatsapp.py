from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.shared.core.deps import RequireAgent, RequireOwner, RequireViewer
from app.infrastructure.persistence.database import get_db
from app.domain.entities import Tenant, User, WhatsAppSession
from app.domain.entities.enums import WhatsAppStatus
from app.presentation.schemas.whatsapp import (
    WhatsAppChatsDebugResponse,
    WhatsAppConnectRequest,
    WhatsAppConnectResponse,
    WhatsAppEmbeddedSignupCompleteRequest,
    WhatsAppEmbeddedSignupConfigResponse,
    WhatsAppMetaConnectRequest,
    WhatsAppMetaTemplateCreate,
    WhatsAppMetaTemplateResponse,
    WhatsAppStatusResponse,
    WhatsAppSyncDebugResponse,
    WhatsAppSyncResponse,
)
from app.application.sync.sync_scheduler import (
    ensure_whatsapp_sync_after_connect,
    schedule_whatsapp_sync,
)
from app.application.billing.subscription_service import get_tenant_subscription, trial_has_expired
from app.application.billing.tenant_service import log_audit
from app.application.whatsapp.whatsapp_service import (
    EvolutionAPIError,
    disconnect_session,
    fetch_gateway_snapshot,
    get_or_create_session,
    link_error_for,
    pairing_code_for,
    pairing_number,
    reconnect_session,
    refresh_session_status,
    release_whatsapp_link,
    start_connection,
    whatsapp_connect_lock,
)

log = logging.getLogger(__name__)


router = APIRouter(prefix="/whatsapp", tags=["whatsapp"])


def _gateway_unavailable_message(exc: EvolutionAPIError) -> str:
    text = str(exc)
    if "WAHA no responde" in text:
        return (
            "WAHA no responde. Inicia Docker y ejecuta: ./scripts/waha-docker.sh "
            "o cambia WHATSAPP_PROVIDER=evolution en el .env"
        )
    if "No se pudo conectar con Evolution API" in text or "Connection refused" in text or "ConnectError" in text:
        return (
            "Evolution API no está corriendo. En otra terminal ejecuta: "
            "./scripts/evolution-mac.sh start"
        )
    if text.startswith("Evolution API error"):
        return "WhatsApp tardó en preparar la conexión. Intenta de nuevo en unos segundos."
    return text


def _gateway_http_error(exc: EvolutionAPIError) -> HTTPException:
    message = _gateway_unavailable_message(exc)
    status_code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if "no responde" in message.lower() or "no está corriendo" in message.lower()
        else status.HTTP_502_BAD_GATEWAY
    )
    return HTTPException(status_code=status_code, detail=message)


def _session_pairing_code(session: WhatsAppSession) -> Optional[str]:
    if session.status != WhatsAppStatus.CONNECTING.value:
        return None
    return pairing_code_for(session.tenant_id)


def _session_link_error(session: WhatsAppSession) -> Optional[str]:
    if session.status != WhatsAppStatus.DISCONNECTED.value:
        return None
    return link_error_for(session.tenant_id)


def _session_phone_lock(session: WhatsAppSession) -> Optional[str]:
    tenant = getattr(session, "tenant", None)
    if tenant is not None:
        return getattr(tenant, "whatsapp_phone_lock", None)
    return None


# Meta ya deja entrar a otros Facebook. El panel vuelve a ofrecer WhatsApp Business.
OFFICIAL_CONNECT_OFFERED = True
# Las cuentas creadas antes de este corte conservan el QR. Las nuevas usan solo la API oficial.
LEGACY_QR_BEFORE = datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc)


def _legacy_qr_emails() -> set[str]:
    from app.config import settings

    return {
        email.strip().lower()
        for email in (settings.legacy_qr_emails or "").split(",")
        if email.strip()
    }


def _tenant_created_before_official_only(tenant: Tenant) -> bool:
    created = getattr(tenant, "created_at", None)
    if created is None:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return created < LEGACY_QR_BEFORE


def _tenant_may_use_legacy_qr(db: Session, tenant: Tenant, session: Optional[WhatsAppSession]) -> bool:
    """El QR sigue para las cuentas que ya existían. Una sesión oficial conectada no vuelve al QR."""
    from app.config import settings

    if (
        session is not None
        and (session.provider or "evolution") == "meta"
        and session.status == WhatsAppStatus.CONNECTED.value
    ):
        return False
    if not OFFICIAL_CONNECT_OFFERED or not (settings.meta_embedded_signup_config_id or "").strip():
        return True
    if _tenant_created_before_official_only(tenant):
        return True
    emails = {
        (email or "").strip().lower()
        for (email,) in db.query(User.email).filter(User.tenant_id == tenant.id).all()
    }
    return bool(emails & _legacy_qr_emails())


def _session_response(
    session: WhatsAppSession,
    *,
    phone_lock: Optional[str] = None,
    legacy_qr_allowed: bool = False,
) -> WhatsAppStatusResponse:
    from app.application.chatwoot.chatwoot_service import chatwoot_panel_url

    return WhatsAppStatusResponse(
        instance_name=session.instance_name,
        status=session.status,
        provider=getattr(session, "provider", None) or "evolution",
        phone_number=session.phone_number,
        phone_lock=phone_lock if phone_lock is not None else _session_phone_lock(session),
        qr_base64=session.qr_base64,
        qr_updated_at=session.qr_updated_at,
        pairing_code=_session_pairing_code(session),
        link_error=_session_link_error(session),
        last_connected_at=session.last_connected_at,
        last_disconnected_at=session.last_disconnected_at,
        chatwoot_inbox_url=chatwoot_panel_url(session),
        meta_phone_number_id=getattr(session, "meta_phone_number_id", None),
        official_migration=_session_official_migration(session),
        legacy_qr_allowed=legacy_qr_allowed,
    )


def _connect_response(session: WhatsAppSession) -> WhatsAppConnectResponse:
    return WhatsAppConnectResponse(
        instance_name=session.instance_name,
        status=session.status,
        provider=getattr(session, "provider", None) or "evolution",
        qr_base64=session.qr_base64,
        qr_updated_at=session.qr_updated_at,
        phone_number=session.phone_number,
        pairing_code=_session_pairing_code(session),
        meta_phone_number_id=getattr(session, "meta_phone_number_id", None),
        official_migration=_session_official_migration(session),
    )


def _session_official_migration(session: WhatsAppSession) -> bool:
    meta = getattr(session, "metadata_json", None) or {}
    return bool(isinstance(meta, dict) and meta.get("official_migration"))


def _pairing_phone(body: Optional[WhatsAppConnectRequest]) -> Optional[str]:
    phone = (body.phone or "").strip() if body else ""
    if not phone:
        return None
    if pairing_number(phone) is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Ese número no parece de WhatsApp. Escríbelo con indicativo, ej. +57 300 123 4567",
        )
    return phone


def _result_of_concurrent_connect(db: Session, tenant_id: uuid.UUID) -> WhatsAppConnectResponse:
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")
    session = get_or_create_session(db, tenant)
    db.commit()
    return _connect_response(session)


@router.post("/connect", response_model=WhatsAppConnectResponse)
def connect_whatsapp(
    request: Request,
    current: RequireOwner,
    db: Session = Depends(get_db),
    body: Optional[WhatsAppConnectRequest] = None,
):
    """Solo el dueño vincula WhatsApp. Un asesor con su celular personal no debe poder escanear el QR."""
    pairing_phone = _pairing_phone(body)
    with whatsapp_connect_lock(current.tenant_id) as owns_connect:
        if not owns_connect:
            return _result_of_concurrent_connect(db, current.tenant_id)
        return _connect_whatsapp(request, current, db, pairing_phone=pairing_phone)


def _reject_new_qr_when_official_signup_is_on(db: Session, tenant: Tenant) -> None:
    """Con el registro oficial activo, el QR queda solo para los correos autorizados."""
    from app.config import settings

    if not (settings.meta_embedded_signup_config_id or "").strip():
        return
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == tenant.id)
        .first()
    )
    if _tenant_may_use_legacy_qr(db, tenant, session):
        return
    if session is not None and (session.provider or "evolution") == "meta":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Este negocio usa WhatsApp oficial. Conéctalo de nuevo con WhatsApp Business.",
        )
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Las conexiones nuevas se hacen con WhatsApp Business, en la ventana de Meta.",
    )


def _require_active_trial_or_plan(db: Session, tenant: Tenant) -> None:
    if trial_has_expired(get_tenant_subscription(db, tenant.id)):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Tu prueba gratis terminó. Activa tu plan para volver a conectar tu WhatsApp.",
        )


def _connect_whatsapp(
    request: Request, current, db: Session, *, pairing_phone: Optional[str] = None
) -> WhatsAppConnectResponse:
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")
    _require_active_trial_or_plan(db, tenant)
    _reject_new_qr_when_official_signup_is_on(db, tenant)

    try:
        session = start_connection(db, tenant, pairing_phone=pairing_phone)
        if _session_official_migration(session) and (session.provider or "evolution") != "meta":
            meta = dict(session.metadata_json or {})
            meta.pop("official_migration", None)
            session.metadata_json = meta
        log_audit(
            db,
            tenant_id=tenant.id,
            user_id=current.id,
            action="whatsapp.connect_started",
            ip_address=request.client.host if request.client else None,
        )
        db.commit()
        db.refresh(session)
        db.refresh(tenant)
    except EvolutionAPIError as exc:
        db.rollback()
        raise _gateway_http_error(exc) from exc

    if tenant.whatsapp_status == WhatsAppStatus.CONNECTED.value:
        ensure_whatsapp_sync_after_connect(tenant.id, force=True)
        from app.application.whatsapp.whatsapp_service import ensure_evolution_webhook

        ensure_evolution_webhook(session, tenant.id, force=True)

    return _connect_response(session)


@router.get("/meta/embedded/config", response_model=WhatsAppEmbeddedSignupConfigResponse)
def meta_embedded_signup_config(current: RequireOwner, db: Session = Depends(get_db)):
    """Config pública para arrancar Embedded Signup en el panel. Oculto si no hay config_id."""
    from app.config import settings

    config_id = (settings.meta_embedded_signup_config_id or "").strip()
    app_id = (settings.meta_app_id or "").strip()
    enabled = OFFICIAL_CONNECT_OFFERED and bool(config_id and app_id)
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    allowed = bool(tenant and _tenant_allows_meta_cloud(db, tenant))
    return WhatsAppEmbeddedSignupConfigResponse(
        enabled=enabled,
        allowed=allowed,
        app_id=app_id if enabled else None,
        config_id=config_id if enabled else None,
        graph_api_version=(settings.meta_graph_api_version or "v21.0").strip(),
        feature_type=(settings.meta_embedded_signup_feature_type or None) if enabled else None,
    )


@router.post("/meta/embedded/complete", response_model=WhatsAppConnectResponse)
def complete_meta_embedded_signup(
    request: Request,
    body: WhatsAppEmbeddedSignupCompleteRequest,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    """Cierra Embedded Signup: canjea el code, registra el número y suscribe el WABA al webhook."""
    from app.application.whatsapp.meta_cloud_service import (
        connect_meta_cloud,
        ensure_cloud_api_phone_registered,
        phone_is_on_business_app,
        resolve_embedded_phone_number_id,
        start_coexistence_sync,
    )
    from app.config import settings
    from app.infrastructure.meta.cloud_api_client import MetaCloudAPIError, meta_cloud_client

    if not (settings.meta_embedded_signup_config_id or "").strip():
        raise HTTPException(status_code=404, detail="Embedded Signup no está configurado")

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")
    _require_active_trial_or_plan(db, tenant)
    if not _tenant_allows_meta_cloud(db, tenant):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="WhatsApp oficial no está habilitado para este negocio.",
        )

    try:
        access_token = meta_cloud_client.exchange_embedded_signup_code(code=body.code)
        phone_number_id = resolve_embedded_phone_number_id(
            waba_id=body.waba_id,
            access_token=access_token,
            phone_number_id=body.phone_number_id or "",
            preferred_phone=getattr(tenant, "whatsapp_phone_lock", None) or "",
        )
        coexistence = bool(body.coexistence) or phone_is_on_business_app(
            phone_number_id=phone_number_id,
            access_token=access_token,
        )
        session = connect_meta_cloud(
            db,
            tenant,
            phone_number_id=phone_number_id,
            access_token=access_token,
            waba_id=body.waba_id,
        )
        ensure_cloud_api_phone_registered(
            session,
            access_token=access_token,
            coexistence=coexistence,
        )
        meta_cloud_client.subscribe_waba_to_app(
            waba_id=body.waba_id,
            access_token=access_token,
            coexistence=coexistence,
        )
        if coexistence:
            meta = dict(session.metadata_json or {})
            meta["coexistence"] = True
            session.metadata_json = meta
            start_coexistence_sync(session, access_token=access_token)
        log_audit(
            db,
            tenant_id=tenant.id,
            user_id=current.id,
            action="whatsapp.meta_embedded_signup",
            ip_address=request.client.host if request.client else None,
        )
        db.commit()
        db.refresh(session)
    except MetaCloudAPIError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _connect_response(session)


@router.post("/migrate-official", response_model=WhatsAppStatusResponse)
def migrate_whatsapp_to_official(
    request: Request,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    """Pasa una cuenta que ya usaba QR a la conexión oficial, sin borrar chats ni configuración."""
    from app.config import settings

    if not OFFICIAL_CONNECT_OFFERED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Por ahora WhatsApp se conecta con el código QR.",
        )
    if not (settings.meta_embedded_signup_config_id or "").strip():
        raise HTTPException(status_code=404, detail="Embedded Signup no está configurado")

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")
    if not _tenant_allows_meta_cloud(db, tenant):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="WhatsApp oficial no está habilitado para este negocio.",
        )

    session = get_or_create_session(db, tenant)
    if (session.provider or "evolution") == "meta" and session.status == WhatsAppStatus.CONNECTED.value:
        return _session_response(
            session,
            phone_lock=getattr(tenant, "whatsapp_phone_lock", None),
            legacy_qr_allowed=_tenant_may_use_legacy_qr(db, tenant, session),
        )
    if session.status == WhatsAppStatus.CONNECTED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Desvincula el WhatsApp actual antes de pasarlo a la API oficial.",
        )

    meta = dict(session.metadata_json or {})
    meta["official_migration"] = True
    session.metadata_json = meta
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="whatsapp.migrate_official_started",
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    db.refresh(session)
    return _session_response(
        session,
        phone_lock=getattr(tenant, "whatsapp_phone_lock", None),
        legacy_qr_allowed=_tenant_may_use_legacy_qr(db, tenant, session),
    )


def _tenant_allows_meta_cloud(db: Session, tenant: Tenant) -> bool:
    from app.config import settings
    from app.application.billing.subscription_service import (
        get_tenant_subscription,
        plan_features_apply,
    )

    if settings.meta_pilot_bypass_plan:
        return True
    sub = get_tenant_subscription(db, tenant.id)
    if sub is None or sub.plan is None or not plan_features_apply(sub):
        return False
    features = sub.plan.features if isinstance(sub.plan.features, dict) else {}
    return bool(features.get("official_whatsapp_api"))


@router.post("/meta/connect", response_model=WhatsAppConnectResponse)
def connect_whatsapp_meta(
    request: Request,
    body: WhatsAppMetaConnectRequest,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    """Vincula WhatsApp oficial (Cloud API). Sin QR: phone_number_id + token permanente."""
    from app.application.whatsapp.meta_cloud_service import connect_meta_cloud
    from app.infrastructure.meta.cloud_api_client import MetaCloudAPIError

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")
    _require_active_trial_or_plan(db, tenant)
    if not _tenant_allows_meta_cloud(db, tenant):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="WhatsApp oficial no está habilitado para este negocio.",
        )

    try:
        session = connect_meta_cloud(
            db,
            tenant,
            phone_number_id=body.phone_number_id,
            access_token=body.access_token,
            waba_id=body.waba_id or "",
            display_phone=body.display_phone or "",
        )
        log_audit(
            db,
            tenant_id=tenant.id,
            user_id=current.id,
            action="whatsapp.meta_connect",
            ip_address=request.client.host if request.client else None,
        )
        db.commit()
        db.refresh(session)
    except MetaCloudAPIError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return _connect_response(session)


@router.post("/reconnect", response_model=WhatsAppConnectResponse)
def reconnect_whatsapp(
    request: Request,
    current: RequireOwner,
    db: Session = Depends(get_db),
    body: Optional[WhatsAppConnectRequest] = None,
):
    """Regenera QR cuando la sesión cayó. Solo el dueño (nunca un asesor con otro celular)."""
    pairing_phone = _pairing_phone(body)
    with whatsapp_connect_lock(current.tenant_id) as owns_connect:
        if not owns_connect:
            return _result_of_concurrent_connect(db, current.tenant_id)
        return _reconnect_whatsapp(request, current, db, pairing_phone=pairing_phone)


def _reconnect_whatsapp(
    request: Request, current, db: Session, *, pairing_phone: Optional[str] = None
) -> WhatsAppConnectResponse:
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")
    _require_active_trial_or_plan(db, tenant)
    _reject_new_qr_when_official_signup_is_on(db, tenant)

    try:
        session = reconnect_session(db, tenant, pairing_phone=pairing_phone)
        log_audit(
            db,
            tenant_id=tenant.id,
            user_id=current.id,
            action="whatsapp.reconnect_started",
            ip_address=request.client.host if request.client else None,
        )
        db.commit()
        db.refresh(session)
    except EvolutionAPIError as exc:
        db.rollback()
        raise _gateway_http_error(exc) from exc

    return _connect_response(session)


@router.get("/status", response_model=WhatsAppStatusResponse)
def whatsapp_status(current: RequireViewer, db: Session = Depends(get_db)):
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")

    instance_name = get_or_create_session(db, tenant).instance_name
    # El panel consulta esto cada 15 s: la conexión vuelve al pool mientras Evolution contesta.
    db.commit()
    snapshot = fetch_gateway_snapshot(instance_name)

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = get_or_create_session(db, tenant)
    binding_repaired = False
    try:
        refresh = refresh_session_status(db, tenant, session, snapshot=snapshot)
        session = refresh.session
        if tenant.whatsapp_status == WhatsAppStatus.CONNECTED.value and session.active_connection_id is None:
            from app.application.conversations.whatsapp_conversation_service import (
                ensure_whatsapp_binding_ready,
            )

            binding_repaired = ensure_whatsapp_binding_ready(
                db,
                tenant=tenant,
                session=session,
            )
        db.commit()
        db.refresh(session)
        db.refresh(tenant)
    except EvolutionAPIError:
        db.rollback()
        session = get_or_create_session(db, tenant)
        refresh = None

    if refresh and refresh.should_sync:
        ensure_whatsapp_sync_after_connect(tenant.id, force=True)
    elif binding_repaired:
        ensure_whatsapp_sync_after_connect(tenant.id, force=True)
    elif tenant.whatsapp_status == WhatsAppStatus.CONNECTED.value and session.active_connection_id:
        from app.domain.entities import Conversation
        from app.infrastructure.cache.redis_client import get_redis

        conv_count = (
            db.query(Conversation)
            .filter(
                Conversation.tenant_id == tenant.id,
                Conversation.whatsapp_connection_id == session.active_connection_id,
            )
            .count()
        )
        from app.config import settings

        boot_key = f"tenant:{tenant.id}:auto_sync:{session.active_connection_id}"
        if (
            settings.whatsapp_import_history_on_connect
            and conv_count == 0
            and get_redis().set(boot_key, "1", nx=True, ex=600)
        ):
            ensure_whatsapp_sync_after_connect(tenant.id, force=True)

    response = _session_response(
        session,
        phone_lock=getattr(tenant, "whatsapp_phone_lock", None),
        legacy_qr_allowed=_tenant_may_use_legacy_qr(db, tenant, session),
    )
    if tenant.whatsapp_status == WhatsAppStatus.CONNECTED.value:
        from app.application.whatsapp.whatsapp_service import ensure_evolution_webhook

        tenant_id = tenant.id
        db.close()
        ensure_evolution_webhook(session, tenant_id, force=False)

    return response


@router.post("/meta/templates", response_model=WhatsAppMetaTemplateResponse)
def create_meta_template(
    body: WhatsAppMetaTemplateCreate,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    """Crea una plantilla de mensaje en el WABA oficial del negocio y la deja en revisión de Meta."""
    from app.application.whatsapp.meta_cloud_service import is_meta_session, read_meta_access_token
    from app.infrastructure.meta.cloud_api_client import MetaCloudAPIError, meta_cloud_client

    session = db.query(WhatsAppSession).filter(WhatsAppSession.tenant_id == current.tenant_id).first()
    if session is None or not is_meta_session(session):
        raise HTTPException(status_code=409, detail="Esta cuenta no está conectada a WhatsApp oficial (Meta)")
    access_token = read_meta_access_token(session)
    if not session.meta_waba_id or not access_token:
        raise HTTPException(status_code=409, detail="Falta el WABA o el token de Meta para esta cuenta")

    component: dict = {"type": "BODY", "text": body.body_text}
    if "{{1}}" in body.body_text:
        component["example"] = {"body_text": [["Juan"]]}
    payload = {
        "name": body.name,
        "language": body.language,
        "category": body.category,
        "components": [component],
    }
    try:
        data = meta_cloud_client.create_message_template(
            waba_id=session.meta_waba_id,
            access_token=access_token,
            payload=payload,
        )
    except MetaCloudAPIError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return WhatsAppMetaTemplateResponse(
        id=str(data.get("id") or ""),
        name=body.name,
        status=str(data.get("status") or "PENDING"),
        category=str(data.get("category") or body.category),
    )


@router.get("/diagnostic")
def whatsapp_diagnostic(current: RequireOwner, db: Session = Depends(get_db)) -> dict:
    from app.application.whatsapp.whatsapp_diagnostic_service import diagnostic_status

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")
    return diagnostic_status(db, tenant)


@router.post("/sync", response_model=WhatsAppSyncResponse)
def sync_whatsapp_chats_endpoint(
    request: Request,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    """Importa chats del celular en background (no bloquea el panel)."""
    from app.infrastructure.cache.redis_client import get_redis
    from app.domain.entities.enums import WhatsAppStatus

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    if tenant is None or session is None:
        raise HTTPException(status_code=404, detail="Sesión WhatsApp no encontrada")

    if tenant.whatsapp_status != WhatsAppStatus.CONNECTED.value:
        raise HTTPException(
            status_code=409,
            detail="WhatsApp no conectado — escanea el QR antes de sincronizar",
        )

    from app.application.chatwoot.chatwoot_service import chatwoot_sync_mode

    sync_label = (
        "Sincronizando chats desde Chatwoot…"
        if chatwoot_sync_mode()
        else "Sincronizando chats del celular…"
    )

    started = schedule_whatsapp_sync(
        tenant.id,
        user_id=current.id,
        ip_address=request.client.host if request.client else None,
        wait_for_history=False,
        delay_seconds=0,
    )
    if not started:
        return WhatsAppSyncResponse(
            status="running",
            message=sync_label,
        )

    return WhatsAppSyncResponse(
        status="started",
        message=sync_label,
    )


@router.get("/debug/chats", response_model=WhatsAppChatsDebugResponse)
def debug_whatsapp_chats(
    current: RequireAgent,
    db: Session = Depends(get_db),
    sample_limit: int = 25,
):
    """Diagnóstico de importación de chats y resolución de nombres (para soporte)."""
    from app.application.sync.chat_debug_service import build_chats_debug_report

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    if tenant is None or session is None:
        raise HTTPException(status_code=404, detail="Sesión WhatsApp no encontrada")

    report = build_chats_debug_report(
        db,
        tenant=tenant,
        session=session,
        sample_limit=max(5, min(sample_limit, 50)),
    )
    return WhatsAppChatsDebugResponse.model_validate(report)


@router.get("/debug/sync", response_model=WhatsAppSyncDebugResponse)
def debug_whatsapp_sync(
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    """Diagnóstico de sincronización en tiempo real (webhooks, cola, mensajes)."""
    from app.application.sync.sync_debug_service import build_sync_debug_report

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    if tenant is None or session is None:
        raise HTTPException(status_code=404, detail="Sesión WhatsApp no encontrada")

    report = build_sync_debug_report(db, tenant=tenant, session=session)
    return WhatsAppSyncDebugResponse.model_validate(report)


@router.post("/enrich-contacts", response_model=WhatsAppSyncResponse)
def enrich_whatsapp_contacts(
    request: Request,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    """Repara nombres lid:… y teléfonos sin reiniciar Evolution (~5 s)."""
    from app.domain.entities.enums import WhatsAppStatus
    from app.application.realtime.realtime_service import publish_panel_event

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    if tenant is None or session is None:
        raise HTTPException(status_code=404, detail="Sesión WhatsApp no encontrada")

    if tenant.whatsapp_status != WhatsAppStatus.CONNECTED.value:
        raise HTTPException(
            status_code=409,
            detail="WhatsApp no conectado — escanea el QR antes de actualizar contactos",
        )

    try:
        refresh = refresh_session_status(db, tenant, session)
        session = refresh.session
        db.commit()
    except EvolutionAPIError:
        db.rollback()

    from app.infrastructure.cache.redis_client import cache_delete, tenant_cache_key

    if session.instance_name:
        cache_delete(tenant_cache_key(session.instance_name, "owner_display_names"))

    from app.application.whatsapp.whatsapp_status import build_owner_display_names

    owner_names = build_owner_display_names(session)
    from app.application.chatwoot.chatwoot_service import (
        chatwoot_sync_mode,
        ensure_chatwoot_integration,
    )

    if chatwoot_sync_mode():
        ensure_chatwoot_integration(db, tenant=tenant, session=session)
        from app.application.chatwoot.chatwoot_inbox_sync import sync_chatwoot_inbox

        stats = sync_chatwoot_inbox(db, tenant=tenant, session=session)
        log_audit(
            db,
            tenant_id=tenant.id,
            user_id=current.id,
            action="whatsapp.contacts_enriched",
            details=stats,
            ip_address=request.client.host if request.client else None,
        )
        db.commit()
        publish_panel_event(
            tenant.id,
            {"type": "sync.completed", "source": "chatwoot", **stats, "status": "completed"},
        )
        return WhatsAppSyncResponse(
            status="completed",
            message=(
                f"Sincronizado desde Chatwoot: {stats.get('conversations', 0)} chats, "
                f"{stats.get('messages', 0)} mensajes."
            ),
        )

    from app.application.sync.contact_identity_service import enrich_tenant_conversations
    from app.application.sync.contact_name_cache_service import (
        backfill_names_from_evolution_api,
        backfill_names_from_evolution_db,
    )

    backfill_names_from_evolution_db(session.instance_name, owner_names=owner_names)
    backfill_names_from_evolution_api(
        session.instance_name, max_pages=15, owner_names=owner_names
    )
    stats = enrich_tenant_conversations(db, tenant=tenant, session=session)
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="whatsapp.contacts_enriched",
        details=stats,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()

    from app.domain.entities import Conversation
    from app.application.realtime.realtime_service import publish_conversation_updated

    rows = (
        db.query(Conversation)
        .filter(
            Conversation.tenant_id == tenant.id,
            Conversation.whatsapp_connection_id == session.active_connection_id,
        )
        .all()
    )
    for row in rows:
        publish_conversation_updated(tenant.id, row)

    publish_panel_event(
        tenant.id,
        {"type": "contacts.enriched", **stats, "status": "completed"},
    )

    return WhatsAppSyncResponse(
        status="completed",
        contacts_enriched=stats["enriched"],
        names_fixed=stats["names_fixed"],
        phones_fixed=stats["phones_fixed"],
        profile_fetched=stats.get("profile_fetched", 0),
        profile_names_fixed=stats.get("profile_names_fixed", 0),
        message=(
            f"Contactos actualizados: {stats['names_fixed']} nombres, "
            f"{stats['phones_fixed']} teléfonos reparados."
            + (
                f" Chats fusionados: {stats.get('conversations_merged', 0)}."
                if stats.get("conversations_merged")
                else ""
            )
            + (
                f" Perfiles WA: {stats.get('profile_names_fixed', 0)} de "
                f"{stats.get('profile_fetched', 0)} consultados."
                if stats.get("profile_fetched")
                else ""
            )
        ),
    )


@router.post("/reset-binding", response_model=WhatsAppStatusResponse)
def reset_whatsapp_binding(
    request: Request,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    """Borra chats de otro celular y empieza vinculación limpia (sin desconectar Evolution)."""
    from app.domain.entities.enums import WhatsAppStatus
    from app.application.conversations.whatsapp_conversation_service import start_new_whatsapp_binding

    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    if tenant is None or session is None:
        raise HTTPException(status_code=404, detail="Sesión WhatsApp no encontrada")

    if tenant.whatsapp_status != WhatsAppStatus.CONNECTED.value:
        raise HTTPException(
            status_code=409,
            detail="WhatsApp no conectado — escanea el QR primero",
        )

    start_new_whatsapp_binding(
        db,
        tenant=tenant,
        session=session,
        instance_name=session.instance_name,
    )
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="whatsapp.binding_reset",
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    db.refresh(session)
    ensure_whatsapp_sync_after_connect(tenant.id, force=True)
    return _session_response(
        session,
        legacy_qr_allowed=_tenant_may_use_legacy_qr(db, tenant, session),
    )


@router.post("/disconnect", status_code=status.HTTP_204_NO_CONTENT)
def disconnect_whatsapp(
    request: Request,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == current.tenant_id)
        .first()
    )
    if tenant is None or session is None:
        raise HTTPException(status_code=404, detail="Sesión WhatsApp no encontrada")

    from app.application.realtime.realtime_service import publish_whatsapp_status

    # Primero se corta en Omitel y se guarda: si Evolution tarda, el sondeo ya no reconecta.
    release_whatsapp_link(tenant, session)
    db.commit()
    publish_whatsapp_status(
        tenant.id,
        status=session.status,
        qr_base64=None,
        phone_number=None,
    )
    disconnect_session(db, tenant, session)
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="whatsapp.disconnected",
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
