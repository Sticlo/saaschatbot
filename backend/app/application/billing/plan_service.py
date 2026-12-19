from __future__ import annotations

import uuid
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.config import settings
from app.domain.entities import DEFAULT_PLAN_ID, Plan

PLAN_FEATURES = {
    "ai_on_reply": True,
    "realtime_panel": True,
    "maps_scraper": True,
    "priority_support": True,
    "ai_daily_replies": 0,
    "ai_daily_classifications": 0,
}

# Montaje (setup) va en features: 0 = gratis en promoción.
PUBLIC_PLANS: list[dict[str, Any]] = [
    {
        "id": DEFAULT_PLAN_ID,
        "slug": "pro",
        "name": "Normal",
        "description": (
            "Omitel completo para atender WhatsApp con IA: panel, catálogo, citas y hasta 5 usuarios. "
            "Montaje gratis en promoción."
        ),
        "price_cop": 200_000,
        "price_usd_cents": 5_000,
        "max_team_members": 5,
        "sort_order": 0,
        "features": {
            **PLAN_FEATURES,
            "setup_fee_cop": 0,
            "setup_fee_label": "Gratis en promoción",
            "tier": "normal",
            "official_whatsapp_api": True,
        },
    },
    {
        "id": uuid.UUID("a0000000-0000-4000-8000-000000000002"),
        "slug": "pro-unrestricted",
        "name": "Pro sin restricciones",
        "description": (
            "La IA responde sin censura de contenido: vende como tu negocio necesita. "
            "Montaje con nosotros opcional (pago único)."
        ),
        "price_cop": 800_000,
        "price_usd_cents": 20_000,
        "max_team_members": 15,
        "sort_order": 1,
        "features": {
            **PLAN_FEATURES,
            "setup_fee_cop": 400_000,
            "setup_fee_optional": True,
            "setup_fee_label": "Opcional · $400.000 pago único",
            "tier": "pro_unrestricted",
            "priority_support": True,
            "unrestricted": True,
            "uncensored_ai": True,
            "official_whatsapp_api": True,
        },
    },
    {
        "id": uuid.UUID("a0000000-0000-4000-8000-000000000003"),
        "slug": "blindado",
        "name": "Blindado",
        "description": (
            "WhatsApp con la API oficial de Meta. Más estable para alto volumen. "
            "A partir de 1.000 chats diarios aplican costos por mensaje adicionales."
        ),
        "price_cop": 2_600_000,
        "price_usd_cents": 65_000,
        "max_team_members": 50,
        "sort_order": 2,
        "features": {
            **PLAN_FEATURES,
            "setup_fee_optional": True,
            "setup_fee_label": "Según operación",
            "tier": "blindado",
            "priority_support": True,
            "unrestricted": True,
            "official_whatsapp_api": True,
            "message_costs_above_daily_chats": 1000,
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
        plan = db.query(Plan).filter(Plan.id == DEFAULT_PLAN_ID).first()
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
    """Idempotente: deja publicados Normal / Pro sin restricciones / Blindado."""
    ensure_public_plans(db)
    plan = db.query(Plan).filter(Plan.id == DEFAULT_PLAN_ID).first()
    assert plan is not None
    return plan


def ensure_public_plans(db: Session) -> list[Plan]:
    """Crea o actualiza los 3 planes públicos (precios y montaje)."""
    kept_slugs = {row["slug"] for row in PUBLIC_PLANS}
    out: list[Plan] = []
    for row in PUBLIC_PLANS:
        plan = db.query(Plan).filter(Plan.slug == row["slug"]).first()
        if plan is None and row["slug"] == "pro":
            # Suscripciones antiguas apuntan al UUID fijo del plan default.
            plan = db.query(Plan).filter(Plan.id == DEFAULT_PLAN_ID).first()
        if plan is None:
            plan = Plan(id=row["id"], slug=row["slug"])
            db.add(plan)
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
        plan.is_public = True
        plan.sort_order = row["sort_order"]
        out.append(plan)

    # Otros planes viejos dejan de verse en /precios (siguen existiendo por suscripciones).
    for other in db.query(Plan).filter(Plan.slug.notin_(kept_slugs)).all():
        if other.is_public:
            other.is_public = False

    db.commit()
    return out
