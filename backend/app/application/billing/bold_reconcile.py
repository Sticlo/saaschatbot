"""Confirma cobros de Bold que quedaron pendientes si el navegador no volvió a consultarlos."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.orm import Session, joinedload

from app.application.billing.bold_service import bold_enabled
from app.application.billing.checkout_service import sync_checkout_with_bold
from app.application.billing.payment_order_service import sync_order_with_bold
from app.domain.entities import PaymentOrder
from app.domain.entities.enums import PaymentOrderStatus
from app.domain.entities.payment_checkout import PaymentCheckout, PaymentCheckoutKind, PaymentCheckoutStatus

LOOKBACK = timedelta(hours=24)
MAX_ROWS = 8


def reconcile_tenant_bold_payments(db: Session, tenant_id: UUID) -> dict[str, Any]:
    """Consulta Bold por los cobros pendientes de este negocio y activa los que ya pagó."""
    activated = False
    checkout_row = None
    order_row = None
    if not bold_enabled():
        return {"activated": False, "checkout": None, "order": None}

    since = datetime.now(timezone.utc) - LOOKBACK
    checkouts = (
        db.query(PaymentCheckout)
        .options(joinedload(PaymentCheckout.plan))
        .filter(
            PaymentCheckout.tenant_id == tenant_id,
            PaymentCheckout.kind == PaymentCheckoutKind.CHECKOUT,
            PaymentCheckout.status == PaymentCheckoutStatus.PENDING,
            PaymentCheckout.created_at >= since,
        )
        .order_by(PaymentCheckout.created_at.desc())
        .limit(MAX_ROWS)
        .all()
    )
    for checkout in checkouts:
        before = checkout.status
        sync_checkout_with_bold(db, checkout=checkout)
        if checkout.status != before:
            db.commit()
            db.refresh(checkout)
        if before != PaymentCheckoutStatus.APPROVED and checkout.status == PaymentCheckoutStatus.APPROVED:
            activated = True
            checkout_row = checkout

    orders = (
        db.query(PaymentOrder)
        .filter(
            PaymentOrder.tenant_id == tenant_id,
            PaymentOrder.status == PaymentOrderStatus.PENDING.value,
            PaymentOrder.created_at >= since,
        )
        .order_by(PaymentOrder.created_at.desc())
        .limit(MAX_ROWS)
        .all()
    )
    for order in orders:
        before = order.status
        sync_order_with_bold(db, order=order)
        if order.status != before:
            db.commit()
            db.refresh(order)
        if before != PaymentOrderStatus.APPROVED.value and order.status == PaymentOrderStatus.APPROVED.value:
            activated = True
            order_row = order

    return {"activated": activated, "checkout": checkout_row, "order": order_row}


def reconcile_recent_bold_payments(db: Session, *, older_than: Optional[datetime] = None) -> int:
    """Barrido: confirma cobros de botón que llevan un rato pendientes."""
    if not bold_enabled():
        return 0
    now = datetime.now(timezone.utc)
    since = now - LOOKBACK
    cutoff = older_than or now
    tenant_ids = {
        row[0]
        for row in db.query(PaymentCheckout.tenant_id)
        .filter(
            PaymentCheckout.kind == PaymentCheckoutKind.CHECKOUT,
            PaymentCheckout.status == PaymentCheckoutStatus.PENDING,
            PaymentCheckout.created_at >= since,
            PaymentCheckout.created_at <= cutoff,
        )
        .all()
    }
    tenant_ids.update(
        row[0]
        for row in db.query(PaymentOrder.tenant_id)
        .filter(
            PaymentOrder.status == PaymentOrderStatus.PENDING.value,
            PaymentOrder.created_at >= since,
            PaymentOrder.created_at <= cutoff,
        )
        .all()
    )
    resolved = 0
    for tenant_id in tenant_ids:
        result = reconcile_tenant_bold_payments(db, tenant_id)
        if result["activated"]:
            resolved += 1
    return resolved
