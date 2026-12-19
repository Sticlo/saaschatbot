from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from sqlalchemy.orm import Session

from app.config import settings
from app.domain.entities import (
    AuditLog,
    Subscription,
    SubscriptionStatus,
    Tenant,
    TenantPlan,
    TenantProfile,
    User,
    UserRole,
)
from app.shared.core.security import slugify
from app.application.billing.plan_service import get_default_plan


def _unique_slug(db: Session, business_name: str) -> str:
    base = slugify(business_name)[:80]
    slug = base
    counter = 1
    while db.query(Tenant).filter(Tenant.slug == slug).first():
        slug = f"{base}-{counter}"
        counter += 1
    return slug


PLACEHOLDER_BUSINESS_PREFIX = "Negocio de "


def placeholder_business_name(full_name: Optional[str]) -> str:
    """Nombre provisional cuando el registro (Google/GitHub) no pregunta por el negocio."""
    first = full_name.split()[0] if full_name and full_name.split() else "Omitel"
    return f"{PLACEHOLDER_BUSINESS_PREFIX}{first}"


def is_placeholder_business_name(name: Optional[str]) -> bool:
    return not (name or "").strip() or (name or "").startswith(PLACEHOLDER_BUSINESS_PREFIX)


def register_tenant_with_owner(
    db: Session,
    *,
    business_name: str,
    owner_name: str,
    email: str,
    hashed_password: Optional[str],
    attribution: Optional[dict] = None,
) -> Tuple[Tenant, User]:
    from app.application.integration.siochat import apply_attribution, record_event

    slug = _unique_slug(db, business_name)
    plan = get_default_plan(db)
    from app.application.billing.credit_service import plan_reply_limit

    tenant = Tenant(
        business_name=business_name,
        slug=slug,
        plan=TenantPlan.TRIAL.value,
        daily_bait_limit=plan.trial_bait_limit,
        plan_credits=plan_reply_limit(plan),
        enforce_credits=True,
        ai_global_enabled=False,
        ai_autostart_pending=True,
    )
    apply_attribution(tenant, attribution)
    db.add(tenant)
    db.flush()

    profile = TenantProfile(tenant_id=tenant.id, onboarding_answers={})
    subscription = Subscription(
        tenant_id=tenant.id,
        plan_id=plan.id,
        status=SubscriptionStatus.TRIAL.value,
        trial_ends_at=datetime.now(timezone.utc) + timedelta(days=settings.trial_days),
    )
    owner = User(
        tenant_id=tenant.id,
        email=email.lower(),
        hashed_password=hashed_password,
        full_name=owner_name,
        role=UserRole.OWNER.value,
    )
    db.add_all([profile, subscription, owner])
    db.flush()
    record_event(db, tenant, "registro")
    return tenant, owner


def log_audit(
    db: Session,
    *,
    tenant_id: Optional[uuid.UUID],
    user_id: Optional[uuid.UUID],
    action: str,
    details: Optional[dict] = None,
    message: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> AuditLog:
    entry = AuditLog(
        tenant_id=tenant_id,
        user_id=user_id,
        action=action,
        details=details,
        message=message,
        ip_address=ip_address,
    )
    db.add(entry)
    return entry
