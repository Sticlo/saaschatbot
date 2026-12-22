from __future__ import annotations

import uuid
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.config import settings
from app.domain.entities import DEFAULT_PLAN_ID, CreditTransaction, Plan, Subscription, Tenant, User
from app.domain.entities.enums import CreditTransactionType, UserRole
from app.application.billing.plan_price import is_legacy_price_email

PLAN_FEATURES = {
    "ai_on_reply": True,
    "realtime_panel": True,
    "maps_scraper": True,
    "priority_support": True,
    "ai_daily_classifications": 0,
    "official_whatsapp_api": True,
    "setup_fee_cop": 0,
    "setup_fee_label": "Gratis en promoción",
}

# El UUID fijo sigue siendo el plan de los clientes actuales. No se publica.
LEGACY_PLAN = {
    "id": DEFAULT_PLAN_ID,
    "slug": "actual",
    "name": "Plan actual",
    "description": "Condiciones vigentes de las cuentas que ya usaban Omitel.",
    "price_cop": 200_000,
    "price_usd_cents": 5_000,
    "max_team_members": 5,
    "sort_order": 90,
    "features": {
        **PLAN_FEATURES,
        "legacy": True,
        "tier": "actual",
        # Los 3 negocios actuales superan 400 respuestas en un día pico. 0 = sin tope diario.
        "ai_daily_replies": 0,
        "ai_monthly_replies": 20_000,
    },
}

PUBLIC_PLANS: list[dict[str, Any]] = [
    {
        "id": uuid.UUID("a0000000-0000-4000-8000-000000000010"),
        "slug": "basico",
        "name": "Básico",
        "description": (
            "Unos 45 a 50 chats al día. Incluye 5.000 respuestas al mes, "
            "cerca de 1.400 conversaciones."
        ),
        "price_cop": 199_000,
        "price_usd_cents": 5_000,
        "max_team_members": 5,
        "sort_order": 0,
        "features": {
            **PLAN_FEATURES,
            "tier": "basico",
            "ai_monthly_replies": 5_000,
            "ai_daily_replies": 400,
            "estimated_chats_month": 1_400,
            "chats_per_day_label": "45 a 50",
        },
    },
    {
        "id": uuid.UUID("a0000000-0000-4000-8000-000000000011"),
        "slug": "pro",
        "name": "Pro",
        "description": (
            "Unos 110 a 120 chats al día. Incluye 12.000 respuestas al mes, "
            "cerca de 3.400 conversaciones."
        ),
        "price_cop": 290_000,
        "price_usd_cents": 7_300,
        "max_team_members": 5,
        "sort_order": 1,
        "features": {
            **PLAN_FEATURES,
            "tier": "pro",
            "ai_monthly_replies": 12_000,
            "ai_daily_replies": 400,
            "estimated_chats_month": 3_400,
            "chats_per_day_label": "110 a 120",
        },
    },
    {
        "id": uuid.UUID("a0000000-0000-4000-8000-000000000012"),
        "slug": "escala",
        "name": "Escala",
        "description": (
            "Unos 200 chats al día o más. Incluye 22.000 respuestas al mes, "
            "cerca de 6.200 conversaciones."
        ),
        "price_cop": 390_000,
        "price_usd_cents": 9_800,
        "max_team_members": 5,
        "sort_order": 2,
        "features": {
            **PLAN_FEATURES,
            "tier": "escala",
            "ai_monthly_replies": 22_000,
            "ai_daily_replies": 400,
            "estimated_chats_month": 6_200,
            "chats_per_day_label": "200 o más",
        },
    },
]


def get_plan_by_slug(db: Session, slug: str) -> Optional[Plan]:
    return (
        db.query(Plan)
        .filter(Plan.slug == slug, Plan.is_active.is_(True))
        .first()
    )


def get_default_plan(db: Session) -> Plan:
    plan = get_plan_by_slug(db, settings.default_plan_slug)
    if plan is None:
        plan = db.query(Plan).filter(Plan.slug == "basico").first()
    if plan is None:
        raise RuntimeError(
            "Plan por defecto no encontrado. Ejecuta: alembic upgrade head"
        )
    return plan


def list_public_plans(db: Session) -> list[Plan]:
    return (
        db.query(Plan)
        .filter(Plan.is_active.is_(True), Plan.is_public.is_(True))
        .order_by(Plan.sort_order.asc(), Plan.price_cop.asc())
        .all()
    )


def ensure_default_plan(db: Session) -> Plan:
    """Idempotente: deja el plan actual de los clientes viejos y publica Básico, Pro y Escala."""
    ensure_public_plans(db)
    return get_default_plan(db)


def _apply_plan_row(plan: Plan, row: dict[str, Any], *, public: bool) -> None:
    plan.slug = row["slug"]
    plan.name = row["name"]
    plan.description = row["description"]
    plan.price_cop = row["price_cop"]
    plan.price_usd_cents = row["price_usd_cents"]
    plan.trial_bait_limit = settings.trial_bait_limit
    plan.daily_bait_limit = 100
    plan.max_team_members = row["max_team_members"]
    plan.features = row["features"]
    plan.is_active = True
    plan.is_public = public
    plan.sort_order = row["sort_order"]


def ensure_public_plans(db: Session) -> list[Plan]:
    """Renombra el plan viejo a `actual` y publica Básico, Pro y Escala."""
    legacy = db.query(Plan).filter(Plan.id == DEFAULT_PLAN_ID).first()
    if legacy is None:
        legacy = db.query(Plan).filter(Plan.slug.in_(("pro", "actual"))).first()
    if legacy is None:
        legacy = Plan(id=LEGACY_PLAN["id"], slug=LEGACY_PLAN["slug"])
        db.add(legacy)
        db.flush()
    _apply_plan_row(legacy, LEGACY_PLAN, public=False)

    kept_slugs = {row["slug"] for row in PUBLIC_PLANS}
    out: list[Plan] = []
    for row in PUBLIC_PLANS:
        plan = db.query(Plan).filter(Plan.slug == row["slug"]).first()
        if plan is None:
            plan = db.query(Plan).filter(Plan.id == row["id"]).first()
        if plan is None:
            plan = Plan(id=row["id"], slug=row["slug"])
            db.add(plan)
        _apply_plan_row(plan, row, public=True)
        out.append(plan)

    for other in db.query(Plan).filter(Plan.slug.notin_(kept_slugs)).all():
        if other.is_public:
            other.is_public = False

    _keep_legacy_clients_on_current_plan(db, legacy)
    db.commit()
    return out


def _keep_legacy_clients_on_current_plan(db: Session, legacy: Plan) -> None:
    """Solo los 3 correos acordados se quedan en el plan de $200.000.

    El resto de cuentas que estaban en el plan viejo pasan a Básico, con el
    cupo de 5.000 y el freno de créditos encendido.
    """
    basico = db.query(Plan).filter(Plan.slug == "basico").first()
    if basico is None:
        return
    rows = (
        db.query(Subscription, User, Tenant)
        .join(Tenant, Tenant.id == Subscription.tenant_id)
        .join(User, User.tenant_id == Tenant.id)
        .filter(Subscription.plan_id == legacy.id, User.role == UserRole.OWNER.value)
        .all()
    )
    for subscription, owner, tenant in rows:
        if is_legacy_price_email(owner.email):
            tenant.enforce_credits = True
            continue
        subscription.plan_id = basico.id
        tenant.enforce_credits = True
        previous = int(tenant.plan_credits or 0)
        if previous > 5_000:
            tenant.plan_credits = 5_000
            db.add(
                CreditTransaction(
                    tenant_id=tenant.id,
                    type=CreditTransactionType.MANUAL_ADJUSTMENT.value,
                    amount=5_000 - previous,
                    balance_after=5_000 + max(0, int(tenant.topup_credits or 0)),
                    description="Ajuste de cupo Básico: el saldo de respaldo pasa a 5.000 respuestas",
                )
            )
