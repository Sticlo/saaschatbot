"""Precio del plan. Los 3 clientes actuales siguen en $200.000 al renovar su plan."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.config import settings
from app.domain.entities import DEFAULT_PLAN_ID, Plan, User
from app.domain.entities.enums import UserRole

LEGACY_MONTHLY_COP = 200_000
PUBLIC_MONTHLY_COP = 199_000
LEGACY_PLAN_SLUG = "actual"
PUBLIC_PLAN_SLUGS = ("basico", "pro", "escala")


def legacy_price_emails() -> set[str]:
    raw = settings.legacy_plan_price_emails or ""
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def tenant_owner_email(db: Session, tenant_id: UUID) -> str:
    owner = (
        db.query(User)
        .filter(User.tenant_id == tenant_id, User.role == UserRole.OWNER.value)
        .order_by(User.created_at.asc())
        .first()
    )
    return (owner.email or "").strip().lower() if owner else ""


def is_legacy_price_email(email: str) -> bool:
    return (email or "").strip().lower() in legacy_price_emails()


def is_legacy_plan(plan: Plan | None) -> bool:
    if plan is None:
        return False
    return plan.id == DEFAULT_PLAN_ID or (plan.slug or "") == LEGACY_PLAN_SLUG


def monthly_price_cop(email: str, plan: Plan | None = None) -> int:
    public = int(plan.price_cop) if plan is not None and plan.price_cop else PUBLIC_MONTHLY_COP
    if is_legacy_price_email(email) and is_legacy_plan(plan):
        return LEGACY_MONTHLY_COP
    return public


def monthly_price_for_tenant(db: Session, tenant_id: UUID, plan: Plan | None = None) -> int:
    return monthly_price_cop(tenant_owner_email(db, tenant_id), plan)


def cycle_price_cop(email: str, concept: str, plan: Plan | None = None) -> int:
    monthly = monthly_price_cop(email, plan)
    if concept == "subscription_quarterly":
        return monthly * 27 // 10
    if concept == "subscription_annual":
        return monthly * 10
    return monthly


def plan_with_price(plan: Plan, price_cop: int) -> Any:
    return SimpleNamespace(
        id=plan.id,
        slug=plan.slug,
        name=plan.name,
        description=plan.description,
        price_cop=price_cop,
        price_usd_cents=plan.price_usd_cents,
        trial_bait_limit=plan.trial_bait_limit,
        daily_bait_limit=plan.daily_bait_limit,
        max_team_members=plan.max_team_members,
        features=plan.features,
        is_active=plan.is_active,
        is_public=plan.is_public,
        sort_order=plan.sort_order,
    )


def summary_with_tenant_price(db: Session, tenant_id: UUID, summary: dict[str, Any]) -> dict[str, Any]:
    plan = summary.get("plan")
    if plan is None:
        return summary
    summary = dict(summary)
    summary["plan"] = plan_with_price(plan, monthly_price_for_tenant(db, tenant_id, plan))
    return summary
