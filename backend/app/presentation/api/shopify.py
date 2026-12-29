from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.application.billing.plan_service import shopify_allowed
from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
from app.application.billing.tenant_service import log_audit
from app.application.integrations import shopify_service
from app.application.integrations.shopify_service import ShopifyError
from app.domain.entities import Tenant
from app.infrastructure.persistence.database import get_db
from app.shared.core.deps import RequireOwner
from app.shared.core.rate_limit import enforce_rate_limit

router = APIRouter(prefix="/shopify", tags=["shopify"])


class ConnectBody(BaseModel):
    shop: str = Field(max_length=120)
    token: str = Field(max_length=200)


def _tenant(db: Session, tenant_id) -> Tenant:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Negocio no encontrado")
    return tenant


@router.get("")
def get_connection(current: RequireOwner, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    profile = get_or_create_tenant_profile(db, tenant.id)
    db.commit()
    return shopify_service.public_view(profile.shopify_connection, allowed=shopify_allowed(db, tenant))


@router.post("/connect")
def connect(body: ConnectBody, request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"shopify:connect:{current.tenant_id}",
        limit=8,
        window_seconds=3600,
        message="Intentaste conectar Shopify muchas veces seguidas. Espera un rato.",
    )
    tenant = _tenant(db, current.tenant_id)
    try:
        view = shopify_service.connect(db, tenant, body.shop, body.token)
    except ShopifyError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="shopify.connected",
        details={"shop": view["shop"], "product_count": view["product_count"]},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return view


@router.post("/sync")
def sync(request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    enforce_rate_limit(
        f"shopify:sync:{current.tenant_id}",
        limit=20,
        window_seconds=3600,
        message="Sincronizaste muchas veces seguidas. Espera un rato.",
    )
    tenant = _tenant(db, current.tenant_id)
    try:
        view = shopify_service.sync(db, tenant)
    except ShopifyError as exc:
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="shopify.synced",
        details={"shop": view["shop"], "product_count": view["product_count"]},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return view


@router.delete("")
def disconnect(request: Request, current: RequireOwner, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    shopify_service.disconnect(db, tenant.id)
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="shopify.disconnected",
        details={},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return shopify_service.public_view(None, allowed=shopify_allowed(db, tenant))
