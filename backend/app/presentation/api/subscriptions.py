from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.shared.core.deps import RequireViewer
from app.infrastructure.persistence.database import get_db
from app.domain.entities import Tenant
from app.presentation.schemas.plans import SubscriptionSummaryResponse
from app.application.billing.plan_price import summary_with_tenant_price
from app.application.billing.plan_service import (
    google_calendar_allowed,
    quotes_allowed,
    shopify_allowed,
    siigo_allowed,
    site_connection_allowed,
)
from app.application.billing.subscription_service import (
    build_subscription_summary,
    get_tenant_subscription,
)

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])


@router.get("/me", response_model=SubscriptionSummaryResponse)
def get_my_subscription(current: RequireViewer, db: Session = Depends(get_db)):
    tenant = db.query(Tenant).filter(Tenant.id == current.tenant_id).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant no encontrado")

    subscription = get_tenant_subscription(db, current.tenant_id)
    if subscription is None or subscription.plan is None:
        raise HTTPException(status_code=404, detail="Suscripción no encontrada")

    summary = build_subscription_summary(tenant, subscription, subscription.plan)
    summary["google_calendar_allowed"] = google_calendar_allowed(db, tenant)
    summary["shopify_allowed"] = shopify_allowed(db, tenant)
    summary["siigo_allowed"] = siigo_allowed(db, tenant)
    summary["site_connection_allowed"] = site_connection_allowed(db, tenant)
    summary["quotes_allowed"] = quotes_allowed(db, tenant)
    return summary_with_tenant_price(db, tenant.id, summary)
