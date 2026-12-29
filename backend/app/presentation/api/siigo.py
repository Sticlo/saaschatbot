from __future__ import annotations

import base64
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.application.ai.ai_service import pause_ai_for_human
from app.application.billing.plan_service import SIIGO_PLAN_MESSAGE, siigo_allowed
from app.application.billing.tenant_service import log_audit
from app.application.integrations import siigo_service
from app.application.integrations.siigo_service import SiigoError
from app.application.orders.order_service import get_order
from app.application.realtime.realtime_service import publish_conversation_updated
from app.application.whatsapp.messaging_policy import MessagingPolicyError
from app.application.whatsapp.whatsapp_gateway import WhatsAppGatewayError
from app.application.whatsapp.whatsapp_service import send_document_data_message
from app.application.whatsapp.whatsapp_status import can_send_whatsapp
from app.domain.entities import Conversation, Tenant, WhatsAppSession
from app.domain.entities.enums import MessageSource
from app.infrastructure.evolution.evolution_client import EvolutionAPIError
from app.infrastructure.persistence.database import get_db
from app.shared.core.deps import RequireAgent, RequireOwner, RequireViewer
from app.shared.core.rate_limit import enforce_rate_limit

router = APIRouter(prefix="/siigo", tags=["siigo"])


class ConnectBody(BaseModel):
    username: str = Field(max_length=180)
    access_key: str = Field(max_length=200)


class DefaultsBody(BaseModel):
    document_id: Optional[int] = None
    seller_id: Optional[int] = None
    payment_id: Optional[int] = None
    tax_id: Optional[int] = None
    product_code: Optional[str] = Field(default=None, max_length=80)


class InvoiceBody(BaseModel):
    order_id: uuid.UUID
    payment_confirmed: bool = False
    authorized: bool = False
    id_type: str = Field(default="13", max_length=4)
    identification: str = Field(max_length=32)
    name: str = Field(default="", max_length=120)
    last_name: str = Field(default="", max_length=80)
    address: str = Field(default="", max_length=256)
    city_code: str = Field(default="11001", max_length=8)
    phone: str = Field(default="", max_length=32)
    product_code: str = Field(default="", max_length=80)
    amount_cop: int = 0
    document_id: Optional[int] = None
    seller_id: Optional[int] = None
    payment_id: Optional[int] = None
    tax_id: Optional[int] = None


class SendBody(BaseModel):
    conversation_id: uuid.UUID


def _tenant(db: Session, tenant_id) -> Tenant:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Negocio no encontrado")
    return tenant


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError) and not isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, SiigoError):
        code = 403 if str(exc) == SIIGO_PLAN_MESSAGE else 400
        return HTTPException(status_code=code, detail=str(exc))
    raise exc


@router.get("")
def get_connection(current: RequireViewer, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    view = siigo_service.connection_view(db, tenant)
    db.commit()
    return view


@router.post("/connect")
def connect(body: ConnectBody, request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"siigo:connect:{current.tenant_id}",
        limit=8,
        window_seconds=3600,
        message="Intentaste conectar Siigo muchas veces seguidas. Espera un rato.",
    )
    tenant = _tenant(db, current.tenant_id)
    try:
        view = siigo_service.connect(db, tenant, body.username, body.access_key)
    except SiigoError as exc:
        db.rollback()
        raise _fail(exc) from exc
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="siigo.connected",
        details={"username": view["username"]},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return view


@router.post("/refresh")
def refresh(request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"siigo:refresh:{current.tenant_id}",
        limit=20,
        window_seconds=3600,
        message="Actualizaste Siigo muchas veces seguidas. Espera un rato.",
    )
    tenant = _tenant(db, current.tenant_id)
    try:
        view = siigo_service.refresh(db, tenant)
    except SiigoError as exc:
        db.commit()
        raise _fail(exc) from exc
    db.commit()
    return view


@router.put("/defaults")
def save_defaults(body: DefaultsBody, current: RequireOwner, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        view = siigo_service.save_defaults(db, tenant, body.model_dump(exclude_unset=True))
    except SiigoError as exc:
        db.rollback()
        raise _fail(exc) from exc
    db.commit()
    return view


@router.delete("")
def disconnect(request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    siigo_service.disconnect(db, tenant.id)
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="siigo.disconnected",
        details={},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return siigo_service.public_view(None, allowed=siigo_allowed(db, tenant), invoices=siigo_service.list_invoices(db, tenant.id))


@router.post("/invoices", status_code=201)
def create_invoice(body: InvoiceBody, request: Request, current: RequireAgent, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"siigo:invoice:{current.tenant_id}",
        limit=30,
        window_seconds=3600,
        message="Emitiste muchas facturas seguidas. Espera un rato.",
    )
    tenant = _tenant(db, current.tenant_id)
    try:
        row = siigo_service.issue_invoice(db, tenant, body.order_id, body.model_dump())
    except (SiigoError, LookupError) as exc:
        db.rollback()
        raise _fail(exc) from exc
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="siigo.invoice",
        details={"invoice_id": str(row.id), "order_id": str(body.order_id), "number": row.number},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    db.refresh(row)
    try:
        from app.application.integrations.google_sheets_service import sync_order_sheet

        sync_order_sheet(db, tenant, get_order(db, tenant.id, body.order_id))
        db.commit()
    except Exception:
        db.rollback()
    return siigo_service.invoice_to_dict(row)


@router.post("/invoices/{invoice_id}/refresh")
def refresh_invoice(invoice_id: uuid.UUID, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        row = siigo_service.refresh_invoice(db, tenant, invoice_id)
    except (SiigoError, LookupError) as exc:
        db.rollback()
        raise _fail(exc) from exc
    db.commit()
    db.refresh(row)
    return siigo_service.invoice_to_dict(row)


@router.get("/invoices/{invoice_id}/pdf")
def download_pdf(invoice_id: uuid.UUID, current: RequireViewer, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        raw, filename = siigo_service.invoice_pdf(db, tenant, invoice_id)
    except (SiigoError, LookupError) as exc:
        raise _fail(exc) from exc
    return Response(
        content=raw,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/invoices/{invoice_id}/send")
def send_invoice(
    invoice_id: uuid.UUID,
    body: SendBody,
    request: Request,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    tenant = _tenant(db, current.tenant_id)
    enforce_rate_limit(
        f"siigo:send:{current.tenant_id}",
        limit=30,
        window_seconds=600,
        message="Enviaste muchas facturas seguidas. Espera un momento.",
    )
    try:
        row = siigo_service.get_invoice(db, tenant.id, invoice_id)
        raw, filename = siigo_service.invoice_pdf(db, tenant, row.id)
    except (SiigoError, LookupError) as exc:
        raise _fail(exc) from exc
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == body.conversation_id, Conversation.tenant_id == tenant.id)
        .first()
    )
    session = db.query(WhatsAppSession).filter(WhatsAppSession.tenant_id == tenant.id).first()
    if conversation is None or session is None:
        raise HTTPException(status_code=404, detail="Conversación o WhatsApp no encontrado")
    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise HTTPException(status_code=409, detail=reason)
    caption = f"Te comparto la factura {row.number or ''}".strip() + "."
    try:
        if pause_ai_for_human(conversation, reason="agent_document"):
            db.flush()
            publish_conversation_updated(tenant.id, conversation)
        send_document_data_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            data_b64=base64.b64encode(raw).decode("ascii"),
            mimetype="application/pdf",
            file_name=filename,
            caption=caption,
            source=MessageSource.AGENT.value,
        )
    except (EvolutionAPIError, WhatsAppGatewayError, MessagingPolicyError) as exc:
        db.rollback()
        code = 403 if isinstance(exc, MessagingPolicyError) else 502
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    if row.order_id:
        try:
            order = get_order(db, tenant.id, row.order_id)
            if order.conversation_id is None:
                order.conversation_id = conversation.id
        except LookupError:
            pass
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="siigo.invoice.sent",
        details={"invoice_id": str(row.id), "number": row.number},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return siigo_service.invoice_to_dict(row)
