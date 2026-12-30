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

# El UUID fijo sigue siendo el plan de los clientes fundadores. No se publica.
LEGACY_PLAN = {
    "id": DEFAULT_PLAN_ID,
    "slug": "fundador",
    "name": "Fundador",
    "description": "Plan de los clientes fundadores. Funciones de Escala y 20.000 respuestas al mes.",
    "price_cop": 200_000,
    "price_usd_cents": 5_000,
    "max_team_members": 10,
    "sort_order": 90,
    "features": {
        **PLAN_FEATURES,
        "legacy": True,
        "tier": "fundador",
        # Los negocios fundadores superan 400 respuestas en un día pico. 0 = sin tope diario.
        "ai_daily_replies": 0,
        "ai_monthly_replies": 20_000,
        "google_calendar": True,
        "shopify": True,
        "siigo": True,
        "site_connection": True,
        "quotes": True,
    },
}
FOUNDER_SLUGS = {"fundador", "actual"}

PUBLIC_PLANS: list[dict[str, Any]] = [
    {
        "id": uuid.UUID("a0000000-0000-4000-8000-000000000010"),
        "slug": "basico",
        "name": "Básico",
        "description": "La IA atiende tu WhatsApp, agenda citas y te avisa cuando alguien quiere comprar.",
        "price_cop": 300_000,
        "price_usd_cents": 8_900,
        "max_team_members": 2,
        "sort_order": 0,
        "features": {
            **PLAN_FEATURES,
            "tier": "basico",
            "ai_monthly_replies": 20_000,
            "ai_daily_replies": 1_600,
            "google_calendar": False,
            "shopify": False,
            "siigo": False,
            "site_connection": False,
            "quotes": False,
        },
    },
    {
        "id": uuid.UUID("a0000000-0000-4000-8000-000000000011"),
        "slug": "pro",
        "name": "Pro",
        "description": "Todo lo de Básico, más Google Calendar, tu página, el cotizador y los recibos.",
        "price_cop": 369_000,
        "price_usd_cents": 10_900,
        "max_team_members": 5,
        "sort_order": 1,
        "features": {
            **PLAN_FEATURES,
            "tier": "pro",
            "ai_monthly_replies": 32_000,
            "ai_daily_replies": 2_600,
            "google_calendar": True,
            "shopify": False,
            "siigo": False,
            "site_connection": True,
            "quotes": True,
        },
    },
    {
        "id": uuid.UUID("a0000000-0000-4000-8000-000000000012"),
        "slug": "escala",
        "name": "Escala",
        "description": "Todo lo de Pro, más conectar Shopify y Siigo, y más cupo para el equipo.",
        "price_cop": 459_000,
        "price_usd_cents": 13_600,
        "max_team_members": 10,
        "sort_order": 2,
        "features": {
            **PLAN_FEATURES,
            "tier": "escala",
            "ai_monthly_replies": 45_000,
            "ai_daily_replies": 3_600,
            "google_calendar": True,
            "shopify": True,
            "siigo": True,
            "site_connection": True,
            "quotes": True,
        },
    },
]


GOOGLE_PLAN_MESSAGE = "Conectar Google va en el plan Pro."
SHOPIFY_PLAN_MESSAGE = "Conectar Shopify va en el plan Escala."
SIIGO_PLAN_MESSAGE = "Conectar Siigo va en el plan Escala."
SITE_PLAN_MESSAGE = "Conectar tu página va en el plan Pro."
QUOTES_PLAN_MESSAGE = "El cotizador va en el plan Pro."


def google_calendar_allowed(db: Session, tenant: Optional[Tenant]) -> bool:
    """Google Calendar: en la prueba, en Pro, en Escala y en el plan de los clientes actuales.

    Básico incluye las citas, no la conexión con Google. Un ajuste de plataforma puede darla o quitarla.
    """
    if tenant is None:
        return False
    from app.application.billing.subscription_service import get_tenant_subscription, trial_is_running
    from app.application.platform.tenant_overrides import tenant_overrides

    features = tenant_overrides(tenant).get("features")
    if isinstance(features, dict) and "google_calendar" in features:
        return bool(features["google_calendar"])
    subscription = get_tenant_subscription(db, tenant.id)
    if subscription is not None and trial_is_running(subscription):
        return True
    plan = subscription.plan if subscription is not None else None
    plan_features = plan.features if plan is not None and isinstance(plan.features, dict) else {}
    if "google_calendar" in plan_features:
        return bool(plan_features["google_calendar"])
    return (plan.slug if plan is not None else "") in {"pro", "escala", *FOUNDER_SLUGS}


def site_connection_allowed(db: Session, tenant: Optional[Tenant]) -> bool:
    """La página web: en la prueba, en Pro, en Escala y en el plan de los clientes actuales."""
    if tenant is None:
        return False
    from app.application.billing.subscription_service import get_tenant_subscription, trial_is_running
    from app.application.platform.tenant_overrides import tenant_overrides

    features = tenant_overrides(tenant).get("features")
    if isinstance(features, dict) and "site_connection" in features:
        return bool(features["site_connection"])
    subscription = get_tenant_subscription(db, tenant.id)
    if subscription is not None and trial_is_running(subscription):
        return True
    plan = subscription.plan if subscription is not None else None
    plan_features = plan.features if plan is not None and isinstance(plan.features, dict) else {}
    if "site_connection" in plan_features:
        return bool(plan_features["site_connection"])
    return (plan.slug if plan is not None else "") in {"pro", "escala", *FOUNDER_SLUGS}


def quotes_allowed(db: Session, tenant: Optional[Tenant]) -> bool:
    """Cotizador y recibos: en la prueba, en Pro, en Escala y en el plan de los clientes actuales."""
    if tenant is None:
        return False
    from app.application.billing.subscription_service import get_tenant_subscription, trial_is_running
    from app.application.platform.tenant_overrides import tenant_overrides

    features = tenant_overrides(tenant).get("features")
    if isinstance(features, dict) and "quotes" in features:
        return bool(features["quotes"])
    subscription = get_tenant_subscription(db, tenant.id)
    if subscription is not None and trial_is_running(subscription):
        return True
    plan = subscription.plan if subscription is not None else None
    plan_features = plan.features if plan is not None and isinstance(plan.features, dict) else {}
    if "quotes" in plan_features:
        return bool(plan_features["quotes"])
    return (plan.slug if plan is not None else "") in {"pro", "escala", *FOUNDER_SLUGS}


def shopify_allowed(db: Session, tenant: Optional[Tenant]) -> bool:
    """Shopify: en la prueba y en Escala. Un ajuste de plataforma puede darlo o quitarlo."""
    if tenant is None:
        return False
    from app.application.billing.subscription_service import get_tenant_subscription, trial_is_running
    from app.application.platform.tenant_overrides import tenant_overrides

    features = tenant_overrides(tenant).get("features")
    if isinstance(features, dict) and "shopify" in features:
        return bool(features["shopify"])
    subscription = get_tenant_subscription(db, tenant.id)
    if subscription is not None and trial_is_running(subscription):
        return True
    plan = subscription.plan if subscription is not None else None
    plan_features = plan.features if plan is not None and isinstance(plan.features, dict) else {}
    if "shopify" in plan_features:
        return bool(plan_features["shopify"])
    return (plan.slug if plan is not None else "") in {"escala", *FOUNDER_SLUGS}


def siigo_allowed(db: Session, tenant: Optional[Tenant]) -> bool:
    """Siigo: en la prueba y en Escala. Un ajuste de plataforma puede darlo o quitarlo."""
    if tenant is None:
        return False
    from app.application.billing.subscription_service import get_tenant_subscription, trial_is_running
    from app.application.platform.tenant_overrides import tenant_overrides

    features = tenant_overrides(tenant).get("features")
    if isinstance(features, dict) and "siigo" in features:
        return bool(features["siigo"])
    subscription = get_tenant_subscription(db, tenant.id)
    if subscription is not None and trial_is_running(subscription):
        return True
    plan = subscription.plan if subscription is not None else None
    plan_features = plan.features if plan is not None and isinstance(plan.features, dict) else {}
    if "siigo" in plan_features:
        return bool(plan_features["siigo"])
    return (plan.slug if plan is not None else "") in {"escala", *FOUNDER_SLUGS}


def team_member_limit(db: Session, tenant: Optional[Tenant]) -> int:
    """Asesores del plan. Un ajuste de plataforma puede subir o bajar el tope."""
    if tenant is None:
        return 5
    from app.application.billing.subscription_service import get_tenant_subscription
    from app.application.platform.tenant_overrides import limit_override

    override = limit_override(tenant, "max_team_members")
    if override is not None:
        return max(1, int(override))
    subscription = get_tenant_subscription(db, tenant.id)
    plan = subscription.plan if subscription is not None else None
    if plan is not None and plan.max_team_members:
        return max(1, int(plan.max_team_members))
    return 5


def get_plan_by_slug(db: Session, slug: str) -> Optional[Plan]:
    clean = (slug or "").strip().lower()
    if clean == "actual":
        clean = "fundador"
    return (
        db.query(Plan)
        .filter(Plan.slug == clean, Plan.is_active.is_(True))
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
    """Idempotente: deja Fundador oculto y publica Básico, Pro y Escala."""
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
    """Deja el plan oculto como Fundador y publica Básico, Pro y Escala."""
    legacy = db.query(Plan).filter(Plan.id == DEFAULT_PLAN_ID).first()
    if legacy is None:
        legacy = db.query(Plan).filter(Plan.slug.in_(("pro", "actual", "fundador"))).first()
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


def _assigned_founder_plan(db: Session, tenant_id) -> bool:
    """Se queda en Fundador si la consola se lo asignó y no se lo quitó después."""
    from app.domain.entities import AuditLog

    row = (
        db.query(AuditLog)
        .filter(AuditLog.tenant_id == tenant_id, AuditLog.action == "platform.plan_changed")
        .order_by(AuditLog.created_at.desc())
        .first()
    )
    details = row.details if row is not None and isinstance(row.details, dict) else {}
    return details.get("to") in {LEGACY_PLAN["name"], "Plan actual"}


def _keep_legacy_clients_on_current_plan(db: Session, legacy: Plan) -> None:
    """Los fundadores y las cuentas que elijas en la consola se quedan en Fundador.

    El resto de cuentas que estaban en el plan viejo pasan a Básico, con el
    cupo de Básico y el freno de créditos encendido.
    """
    basico = db.query(Plan).filter(Plan.slug == "basico").first()
    if basico is None:
        return
    from app.application.billing.credit_service import plan_reply_limit

    basico_limit = plan_reply_limit(basico)
    rows = (
        db.query(Subscription, User, Tenant)
        .join(Tenant, Tenant.id == Subscription.tenant_id)
        .join(User, User.tenant_id == Tenant.id)
        .filter(Subscription.plan_id == legacy.id, User.role == UserRole.OWNER.value)
        .all()
    )
    for subscription, owner, tenant in rows:
        if is_legacy_price_email(owner.email) or _assigned_founder_plan(db, tenant.id):
            tenant.enforce_credits = True
            continue
        subscription.plan_id = basico.id
        tenant.enforce_credits = True
        previous = int(tenant.plan_credits or 0)
        if previous > basico_limit:
            tenant.plan_credits = basico_limit
            db.add(
                CreditTransaction(
                    tenant_id=tenant.id,
                    type=CreditTransactionType.MANUAL_ADJUSTMENT.value,
                    amount=basico_limit - previous,
                    balance_after=basico_limit + max(0, int(tenant.topup_credits or 0)),
                    description="Ajuste de cupo Básico: el saldo de respaldo pasa al cupo de Básico",
                )
            )
