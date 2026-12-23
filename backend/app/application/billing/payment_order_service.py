"""Órdenes de pago en Wompi para suscripciones por ciclo y paquetes prepago de créditos."""
from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote

from sqlalchemy.orm import Session

from app.application.billing.credit_service import (
    add_topup_credits,
    apply_paid_plan_quota,
    plan_reply_limit,
)
from app.application.billing.plan_price import (
    is_legacy_plan,
    is_legacy_price_email,
    tenant_owner_email,
)
from app.application.billing.plan_service import get_default_plan, get_plan_by_slug
from app.application.billing.subscription_service import activate_paid_subscription, get_tenant_subscription
from app.application.billing.tenant_service import log_audit
from app.application.billing.bold_service import (
    bold_enabled,
    bold_integrity_signature,
    bold_return_url,
    bold_status_to_checkout,
    bold_voucher_matches,
    fetch_bold_voucher,
)
from app.application.billing.wompi_service import (
    WompiError,
    build_integrity_signature,
    cop_to_wompi_cents,
    fetch_transaction,
    find_transaction_by_reference,
    wompi_enabled,
)
from app.config import settings
from app.domain.entities import PaymentOrder, Tenant, User
from app.domain.entities.enums import (
    BillingCycle,
    PaymentOrderConcept,
    PaymentOrderStatus,
    PlanStatus,
    TenantPlan,
)
from app.infrastructure.cache.redis_client import cache_set, tenant_cache_key

log = logging.getLogger(__name__)


class PaymentOrderError(ValueError):
    pass


@dataclass(frozen=True)
class OrderConceptSpec:
    concept: str
    label: str
    amount_cop: int
    credits_to_add: int
    is_subscription: bool
    billing_cycle: Optional[str] = None
    period_days: int = 0
    badge: Optional[str] = None


ORDER_CATALOG: dict[str, OrderConceptSpec] = {
    PaymentOrderConcept.SUBSCRIPTION_MONTHLY.value: OrderConceptSpec(
        concept=PaymentOrderConcept.SUBSCRIPTION_MONTHLY.value,
        label="Plan Mensual",
        amount_cop=199_000,
        credits_to_add=0,
        is_subscription=True,
        billing_cycle=BillingCycle.MONTHLY.value,
        period_days=30,
    ),
    PaymentOrderConcept.SUBSCRIPTION_QUARTERLY.value: OrderConceptSpec(
        concept=PaymentOrderConcept.SUBSCRIPTION_QUARTERLY.value,
        label="Plan Trimestral · -10%",
        amount_cop=537_300,
        credits_to_add=0,
        is_subscription=True,
        billing_cycle=BillingCycle.QUARTERLY.value,
        period_days=90,
        badge="-10%",
    ),
    PaymentOrderConcept.SUBSCRIPTION_ANNUAL.value: OrderConceptSpec(
        concept=PaymentOrderConcept.SUBSCRIPTION_ANNUAL.value,
        label="Plan Anual · 2 meses gratis",
        amount_cop=1_990_000,
        credits_to_add=0,
        is_subscription=True,
        billing_cycle=BillingCycle.ANNUAL.value,
        period_days=365,
        badge="2 meses gratis",
    ),
    PaymentOrderConcept.TOPUP_10K.value: OrderConceptSpec(
        concept=PaymentOrderConcept.TOPUP_10K.value,
        label="+10.000 respuestas IA (no vencen)",
        amount_cop=50_000,
        credits_to_add=10_000,
        is_subscription=False,
    ),
    PaymentOrderConcept.TOPUP_20K.value: OrderConceptSpec(
        concept=PaymentOrderConcept.TOPUP_20K.value,
        label="+20.000 respuestas IA (no vencen)",
        amount_cop=100_000,
        credits_to_add=20_000,
        is_subscription=False,
        badge="Más elegido",
    ),
    PaymentOrderConcept.TOPUP_50K.value: OrderConceptSpec(
        concept=PaymentOrderConcept.TOPUP_50K.value,
        label="+50.000 respuestas IA (no vencen)",
        amount_cop=250_000,
        credits_to_add=50_000,
        is_subscription=False,
    ),
}

# Las recargas ya no se venden. El catálogo queda solo para cumplir órdenes viejas.
TOPUP_PACKAGES: list[OrderConceptSpec] = []


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def new_order_reference(tenant_id: Any) -> str:
    token = secrets.token_hex(6)
    tenant_part = str(tenant_id).replace("-", "")[:8]
    return f"ord-{tenant_part}-{token}"


def site_order_return_url(reference: str) -> str:
    base = f"{settings.site_public_url.rstrip('/')}/mi-plan"
    return f"{base}?order=done&ref={quote(reference)}"


def _subscription_plan_for_order(
    db: Session,
    *,
    tenant: Tenant,
    user: User,
    plan_slug: Optional[str],
):
    subscription = get_tenant_subscription(db, tenant.id)
    current = subscription.plan if subscription is not None else None
    slug = (plan_slug or "").strip().lower()
    if not slug:
        slug = (current.slug if current is not None else "") or settings.default_plan_slug
    plan = get_plan_by_slug(db, slug)
    if plan is None:
        raise PaymentOrderError("Plan no disponible.")
    legacy = is_legacy_price_email(user.email) or is_legacy_price_email(tenant_owner_email(db, tenant.id))
    if (
        legacy
        and current is not None
        and is_legacy_plan(current)
        and (plan.slug or "") == "basico"
    ):
        # Precios solo muestra los planes públicos: el cliente actual renueva el suyo.
        return current
    if plan.is_public:
        return plan
    if legacy and current is not None and current.id == plan.id:
        return plan
    raise PaymentOrderError("Plan no disponible.")


def create_payment_order(
    db: Session,
    *,
    tenant: Tenant,
    user: User,
    concept: str,
    plan_slug: Optional[str] = None,
) -> dict[str, Any]:
    if not bold_enabled():
        raise PaymentOrderError("Pagos aún no están configurados en el servidor.")

    spec = ORDER_CATALOG.get((concept or "").strip().lower())
    if spec is None:
        raise PaymentOrderError("Concepto de pago inválido.")
    if not spec.is_subscription:
        raise PaymentOrderError("Las recargas ya no están disponibles. Si necesitas más respuestas, sube de plan.")

    from app.application.billing.bold_service import charge_amount_cop
    from app.application.billing.plan_price import cycle_price_cop, tenant_owner_email

    plan = _subscription_plan_for_order(db, tenant=tenant, user=user, plan_slug=plan_slug)
    owner_email = tenant_owner_email(db, tenant.id) or user.email
    list_amount = cycle_price_cop(owner_email, spec.concept, plan)
    amount_cop = charge_amount_cop(user.email, list_amount)
    amount_in_cents = cop_to_wompi_cents(amount_cop)
    reference = new_order_reference(tenant.id)
    integrity_signature = bold_integrity_signature(reference, amount_cop)
    from app.application.platform.tenant_overrides import limit_override

    override = limit_override(tenant, "ai_monthly_replies")
    credits = override if override is not None and override > 0 else plan_reply_limit(plan)
    label = f"{plan.name} · {spec.label} ({credits:,} respuestas/mes)".replace(",", ".")

    order = PaymentOrder(
        tenant_id=tenant.id,
        reference=reference,
        concept=spec.concept,
        plan_slug=plan.slug,
        amount_cop=amount_cop,
        credits_to_add=credits,
        status=PaymentOrderStatus.PENDING.value,
        customer_email=user.email.lower(),
    )
    db.add(order)
    db.flush()

    from app.application.billing.checkout_service import wompi_return_base_url

    return_path = "/mi-plan"
    redirect_url = bold_return_url(return_path, reference)

    return {
        "provider": "bold",
        "reference": reference,
        "concept": spec.concept,
        "label": label,
        "amount_cop": amount_cop,
        "amount_in_cents": amount_in_cents,
        "credits_to_add": credits,
        "currency": "COP",
        "public_key": settings.bold_identity_key,
        "integrity_signature": integrity_signature,
        "redirect_url": redirect_url,
        "description": label[:100],
        "customer_email": user.email,
        "customer_name": user.full_name or user.email.split("@")[0],
    }


def get_order_by_reference(db: Session, reference: str) -> Optional[PaymentOrder]:
    return db.query(PaymentOrder).filter(PaymentOrder.reference == reference).first()


def get_order_for_tenant(
    db: Session, *, tenant_id: Any, reference: str
) -> Optional[PaymentOrder]:
    return (
        db.query(PaymentOrder)
        .filter(
            PaymentOrder.tenant_id == tenant_id,
            PaymentOrder.reference == reference,
        )
        .first()
    )


def transaction_matches_order(order: PaymentOrder, transaction: dict[str, Any]) -> bool:
    reference = str(transaction.get("reference") or "").strip()
    try:
        amount = int(transaction.get("amount_in_cents"))
    except (TypeError, ValueError):
        amount = None
    currency = str(transaction.get("currency") or "").upper()
    expected_cents = cop_to_wompi_cents(order.amount_cop)
    ok = reference == order.reference and amount == expected_cents and currency == "COP"
    if not ok:
        log.warning(
            "Wompi tx no coincide con orden %s: ref=%s monto=%s/%s moneda=%s",
            order.reference,
            reference,
            amount,
            expected_cents,
            currency,
        )
    return ok


def fulfill_payment_order(
    db: Session,
    *,
    order: PaymentOrder,
    gateway_tx_id: Optional[str],
    wompi_status: str,
    failure_reason: Optional[str] = None,
) -> bool:
    """Aplica el pago aprobado (suscripción o recarga) de forma idempotente."""
    # Bloquea la orden para evitar doble abono si llegan webhook y retorno al mismo tiempo.
    locked = (
        db.query(PaymentOrder)
        .filter(PaymentOrder.id == order.id)
        .with_for_update()
        .first()
    )
    if locked is None:
        return False
    if locked.status in (PaymentOrderStatus.APPROVED.value, PaymentOrderStatus.DECLINED.value):
        return False

    normalized = (wompi_status or "").upper()
    if normalized != "APPROVED":
        if normalized in ("DECLINED", "VOIDED", "ERROR"):
            locked.status = PaymentOrderStatus.DECLINED.value
            locked.failure_reason = (failure_reason or normalized)[:300]
            if gateway_tx_id:
                locked.gateway_tx_id = gateway_tx_id
            db.flush()
        return False

    spec = ORDER_CATALOG.get(locked.concept)
    tenant = db.query(Tenant).filter(Tenant.id == locked.tenant_id).with_for_update().first()
    if spec is None or tenant is None:
        log.error("PaymentOrder %s con concepto/tenant inválido", locked.reference)
        return False

    now = datetime.now(timezone.utc)
    locked.status = PaymentOrderStatus.APPROVED.value
    locked.gateway_tx_id = gateway_tx_id
    locked.paid_at = now

    if spec.is_subscription:
        base_start = now
        if (
            tenant.plan_status == PlanStatus.ACTIVE.value
            and tenant.current_period_end is not None
            and _aware(tenant.current_period_end) > now
        ):
            base_start = _aware(tenant.current_period_end)
        new_end = base_start + timedelta(days=spec.period_days)

        tenant.plan_status = PlanStatus.ACTIVE.value
        tenant.billing_cycle = spec.billing_cycle or BillingCycle.MONTHLY.value
        tenant.current_period_end = new_end
        tenant.plan = TenantPlan.PAID.value
        cache_set(tenant_cache_key(str(tenant.id), "plan"), tenant.plan, ttl_seconds=900)

        sub = get_tenant_subscription(db, tenant.id)
        plan = None
        if locked.plan_slug:
            plan = get_plan_by_slug(db, locked.plan_slug)
        if plan is None and sub is not None:
            plan = sub.plan
        if plan is None:
            plan = get_default_plan(db)

        from app.application.billing.plan_price import tenant_owner_email

        legacy = is_legacy_price_email(tenant_owner_email(db, tenant.id)) and is_legacy_plan(plan)
        apply_paid_plan_quota(
            db,
            tenant=tenant,
            plan=plan,
            description=f"Activación {plan.name}",
            next_reset_at=now + timedelta(days=30),
            legacy=legacy,
        )

        if sub is not None:
            activate_paid_subscription(
                db,
                tenant=tenant,
                subscription=sub,
                plan=plan,
                wompi_transaction_id=gateway_tx_id,
                period_start=now,
                period_end=new_end,
            )

        log_audit(
            db,
            tenant_id=tenant.id,
            user_id=None,
            action="subscription.activated",
            details={
                "concept": spec.concept,
                "billing_cycle": tenant.billing_cycle,
                "reference": locked.reference,
                "gateway_tx_id": gateway_tx_id,
                "amount_cop": locked.amount_cop,
            },
            ip_address=None,
        )
    else:
        credits = int(locked.credits_to_add or spec.credits_to_add)
        formatted = f"{credits:,}".replace(",", ".")
        add_topup_credits(
            db,
            tenant_id=tenant.id,
            credits=credits,
            description=f"Recarga paquete +{formatted} respuestas",
        )
        log_audit(
            db,
            tenant_id=tenant.id,
            user_id=None,
            action="credits.topup_purchased",
            details={
                "concept": spec.concept,
                "credits_added": credits,
                "reference": locked.reference,
                "gateway_tx_id": gateway_tx_id,
                "amount_cop": locked.amount_cop,
            },
            ip_address=None,
        )

    from app.application.integration.siochat import record_event

    record_event(db, tenant, "pago", monto=locked.amount_cop)
    db.flush()
    return True


def sync_order_with_wompi(
    db: Session, *, order: PaymentOrder, transaction_id: str
) -> bool:
    transaction = fetch_transaction(transaction_id)
    if not transaction or not transaction_matches_order(order, transaction):
        return False
    return fulfill_payment_order(
        db,
        order=order,
        gateway_tx_id=str(transaction.get("id") or transaction_id),
        wompi_status=str(transaction.get("status") or ""),
        failure_reason=transaction.get("status_message"),
    )


def sync_order_with_bold(db: Session, *, order: PaymentOrder) -> bool:
    voucher = fetch_bold_voucher(order.reference)
    if not voucher:
        return False
    status = str(voucher.get("payment_status") or "").upper()
    if status in {"", "NO_TRANSACTION_FOUND", "PROCESSING", "PENDING"}:
        return False
    if not bold_voucher_matches(voucher, reference=order.reference, amount_cop=order.amount_cop):
        log.warning("Bold voucher no coincide con orden %s", order.reference)
        return False
    return fulfill_payment_order(
        db,
        order=order,
        gateway_tx_id=str(voucher.get("transaction_id") or "") or None,
        wompi_status=bold_status_to_checkout(status),
        failure_reason=status,
    )


def sync_order_by_reference(db: Session, *, order: PaymentOrder) -> bool:
    if bold_enabled():
        return sync_order_with_bold(db, order=order)
    try:
        transaction = find_transaction_by_reference(order.reference)
    except WompiError:
        return False
    if not transaction or not transaction.get("id"):
        return False
    status = str(transaction.get("status") or "").upper()
    if status == "PENDING" or not transaction_matches_order(order, transaction):
        return False
    return fulfill_payment_order(
        db,
        order=order,
        gateway_tx_id=str(transaction["id"]),
        wompi_status=status,
        failure_reason=transaction.get("status_message"),
    )


def handle_wompi_order_event(db: Session, event: dict[str, Any]) -> bool:
    """Procesa un evento `transaction.updated` si corresponde a una `PaymentOrder`.
    Retorna True si encontró la orden (procesada o ignorada), False si no pertenece a `payment_orders`."""
    if event.get("event") != "transaction.updated":
        return False

    transaction = (event.get("data") or {}).get("transaction") or {}
    reference = str(transaction.get("reference") or "").strip()
    if not reference:
        return False

    order = get_order_by_reference(db, reference)
    if order is None:
        return False

    tx_id = str(transaction.get("id") or "").strip()
    confirmed = fetch_transaction(tx_id) if tx_id else None
    if confirmed is not None:
        transaction = confirmed
    elif (transaction.get("status") or "").upper() == "APPROVED" and (settings.wompi_private_key or "").strip():
        log.warning("No se pudo confirmar en Wompi la orden %s (tx %s); se reintenta luego", reference, tx_id)
        return True

    if not transaction_matches_order(order, transaction):
        return True

    fulfill_payment_order(
        db,
        order=order,
        gateway_tx_id=str(transaction.get("id") or tx_id) or None,
        wompi_status=str(transaction.get("status") or ""),
        failure_reason=transaction.get("status_message"),
    )
    return True
