from __future__ import annotations

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
from app.application.billing.tenant_service import log_audit
from app.application.integrations import google_sheets_service
from app.application.integrations.google_sheets_service import SheetsError
from app.application.orders.order_service import (
    STATUSES,
    OrderError,
    get_order,
    list_orders,
    order_to_dict,
    save_invoice_data,
    set_status,
)
from app.application.realtime.realtime_service import publish_panel_event
from app.domain.entities import Conversation, Tenant
from app.infrastructure.persistence.database import get_db
from app.shared.core.deps import RequireAgent, RequireOwner, RequireViewer
from app.shared.core.rate_limit import enforce_rate_limit

router = APIRouter(prefix="/orders", tags=["orders"])


class OrderUpdate(BaseModel):
    status: str = Field(pattern="^(" + "|".join(STATUSES) + ")$")
    tracking: str = Field(default="", max_length=120)
    notify_customer: bool = True


class OrderInvoiceBody(BaseModel):
    invoice_requested: Optional[bool] = None
    invoice_id_type: Optional[str] = Field(default=None, max_length=4)
    invoice_number: Optional[str] = Field(default=None, max_length=32)
    invoice_name: Optional[str] = Field(default=None, max_length=160)
    invoice_email: Optional[str] = Field(default=None, max_length=180)
    invoice_done: Optional[bool] = None


class OrderResponse(BaseModel):
    id: str
    conversation_id: Optional[str] = None
    contact_name: str = ""
    contact_phone: str = ""
    items: str
    total: str = ""
    customer: str = ""
    delivery: str = ""
    payment: str = ""
    payment_proof: bool = False
    invoice_requested: bool = False
    invoice_id_type: str = ""
    invoice_number: str = ""
    invoice_name: str = ""
    invoice_email: str = ""
    invoice_done: bool = False
    status: str
    tracking: str = ""
    dispatched_at: Optional[str] = None
    mail_notice_sent_at: Optional[str] = None
    created_at: Optional[str] = None
    customer_notified: bool = False


def _sync_sheet(db: Session, tenant_id, order) -> None:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        return
    google_sheets_service.sync_order_sheet(db, tenant, order)


def _notify_sale_mail(db: Session, tenant: Tenant | None, order) -> None:
    if tenant is None:
        return
    from app.application.integrations.company_mail_service import try_ai_notice

    try_ai_notice(db, tenant, order)
    db.commit()


@router.get("", response_model=list[OrderResponse])
def get_orders(current: RequireViewer, db: Session = Depends(get_db)):
    return [OrderResponse(**order_to_dict(o)) for o in list_orders(db, current.tenant_id)]


@router.get("/sheets")
def get_sheets(current: RequireViewer, db: Session = Depends(get_db)):
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    db.commit()
    return google_sheets_service.sheets_status(db, profile, current.tenant_id)


@router.post("/sheets/connect")
def connect_sheets(current: RequireOwner, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"sheets:connect:{current.tenant_id}",
        limit=8,
        window_seconds=3600,
        message="Intentaste conectar la hoja muchas veces seguidas. Espera un rato.",
    )
    get_or_create_tenant_profile(db, current.tenant_id)
    db.commit()
    try:
        url = google_sheets_service.start_sheets_connect(tenant_id=current.tenant_id, user_id=current.id)
    except SheetsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"url": url}


@router.post("/sheets/sync")
def sync_sheets(current: RequireOwner, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"sheets:sync:{current.tenant_id}",
        limit=20,
        window_seconds=3600,
        message="Actualizaste la hoja muchas veces seguidas. Espera un rato.",
    )
    tenant = db.get(Tenant, current.tenant_id)
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    if tenant is None or not google_sheets_service.sheets_status(db, profile, current.tenant_id)["connected"]:
        raise HTTPException(status_code=400, detail="Primero conecta Google Sheets.")
    tenant.profile = profile
    result = google_sheets_service.sync_open_orders(db, tenant)
    db.commit()
    view = google_sheets_service.sheets_status(db, profile, current.tenant_id)
    view.update(result)
    return view


@router.delete("/sheets")
def disconnect_sheets(current: RequireOwner, db: Session = Depends(get_db)):
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    google_sheets_service.disconnect_sheets(profile)
    db.commit()
    return google_sheets_service.sheets_status(db, profile, current.tenant_id)


@router.patch("/{order_id}", response_model=OrderResponse)
def patch_order(order_id: uuid.UUID, body: OrderUpdate, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    try:
        order = get_order(db, current.tenant_id, order_id)
        notified = set_status(
            db, tenant, order, body.status, tracking=body.tracking, notify_customer=body.notify_customer
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OrderError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action=f"order.{body.status}",
        details={"order_id": str(order.id), "tracking": order.tracking or None},
    )
    db.commit()
    db.refresh(order)
    _sync_sheet(db, current.tenant_id, order)
    db.commit()
    _notify_sale_mail(db, tenant, order)
    publish_panel_event(current.tenant_id, {"type": "orders.updated"})
    if order.conversation_id:
        conversation = db.get(Conversation, order.conversation_id)
        if conversation is not None:
            from app.application.realtime.realtime_service import publish_conversation_updated

            publish_conversation_updated(current.tenant_id, conversation)
    return OrderResponse(**order_to_dict(order), customer_notified=notified)


@router.patch("/{order_id}/invoice", response_model=OrderResponse)
def patch_order_invoice(
    order_id: uuid.UUID, body: OrderInvoiceBody, current: RequireAgent, db: Session = Depends(get_db)
):
    try:
        order = get_order(db, current.tenant_id, order_id)
        save_invoice_data(order, body.model_dump(exclude_unset=True))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OrderError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="order.invoice_ready",
        details={"order_id": str(order.id), "invoice_done": order.invoice_done},
    )
    db.commit()
    db.refresh(order)
    _sync_sheet(db, current.tenant_id, order)
    db.commit()
    publish_panel_event(current.tenant_id, {"type": "orders.updated"})
    return OrderResponse(**order_to_dict(order))
