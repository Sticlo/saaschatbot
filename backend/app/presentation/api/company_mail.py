from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
from app.application.billing.tenant_service import log_audit
from app.application.integrations import company_mail_service
from app.application.integrations.company_mail_service import MailError
from app.application.orders.order_service import get_order, order_to_dict
from app.application.realtime.realtime_service import publish_panel_event
from app.domain.entities import Tenant
from app.infrastructure.persistence.database import get_db
from app.presentation.api.orders import OrderResponse
from app.shared.core.deps import RequireAgent, RequireOwner, RequireViewer
from app.shared.core.rate_limit import enforce_rate_limit

router = APIRouter(prefix="/mail", tags=["mail"])


class MailSettingsBody(BaseModel):
    mode: str = Field(default="manual", max_length=12)
    recipients: list[str] = Field(default_factory=list, max_length=8)


class MailConnectBody(BaseModel):
    provider: str = Field(max_length=20)
    from_email: str = Field(max_length=180)
    password: str = Field(max_length=200)
    host: str = Field(default="", max_length=180)
    port: int = 587
    username: str = Field(default="", max_length=180)


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError) and not isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, MailError):
        return HTTPException(status_code=400, detail=str(exc))
    raise exc


@router.get("")
def get_mail(current: RequireViewer, db: Session = Depends(get_db)):
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    db.commit()
    return company_mail_service.connection_view(profile)


@router.put("")
def save_mail(body: MailSettingsBody, request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    try:
        view = company_mail_service.save_settings(profile, mode=body.mode, recipients=body.recipients)
    except MailError as exc:
        db.rollback()
        raise _fail(exc) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="mail.settings_updated",
        details={"mode": view["mode"], "recipients": len(view["recipients"])},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return view


@router.post("/connect")
def connect_mail(body: MailConnectBody, request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"mail:connect:{current.tenant_id}",
        limit=8,
        window_seconds=3600,
        message="Intentaste conectar el correo muchas veces seguidas. Espera un rato.",
    )
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    try:
        view = company_mail_service.connect(
            profile,
            provider=body.provider,
            from_email=body.from_email,
            password=body.password,
            host=body.host,
            port=body.port,
            username=body.username,
        )
    except MailError as exc:
        db.rollback()
        raise _fail(exc) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="mail.connected",
        details={"provider": view["provider"], "from_email": view["from_email"]},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return view


@router.post("/test")
def test_mail(request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"mail:test:{current.tenant_id}",
        limit=6,
        window_seconds=3600,
        message="Enviaste muchas pruebas seguidas. Espera un rato.",
    )
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    try:
        view = company_mail_service.send_test(profile)
    except MailError as exc:
        db.commit()
        raise _fail(exc) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="mail.test_sent",
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return view


@router.delete("")
def disconnect_mail(request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    view = company_mail_service.disconnect(profile)
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="mail.disconnected",
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return view


@router.post("/orders/{order_id}", response_model=OrderResponse)
def send_order_mail(order_id: uuid.UUID, request: Request, current: RequireAgent, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"mail:order:{current.tenant_id}",
        limit=30,
        window_seconds=3600,
        message="Enviaste muchos avisos seguidos. Espera un rato.",
    )
    tenant = db.get(Tenant, current.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Negocio no encontrado")
    try:
        order = get_order(db, current.tenant_id, order_id)
        company_mail_service.send_sale_notice(db, tenant, order)
    except (LookupError, MailError) as exc:
        db.commit()
        raise _fail(exc) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="mail.sale_notice",
        details={"order_id": str(order.id)},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    db.refresh(order)
    publish_panel_event(current.tenant_id, {"type": "orders.updated"})
    return OrderResponse(**order_to_dict(order))
