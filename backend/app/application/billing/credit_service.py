"""Servicio centralizado de créditos de IA (bolsa mensual + recargas prepago que no vencen).

Reglas clave:
- Modo Legado (`enforce_credits = False`): nunca bloquea la IA ni envía alertas, pero registra
  el consumo real en `credit_transactions` (shadow mode) para métricas exactas.
  Las cuentas vivas quedan con el freno encendido; este modo solo aplica si se apaga a mano.
- Modo Controlado (`enforce_credits = True`): valida `plan_status == 'active'` y saldo > 0
  antes de invocar DeepSeek o Gemini; al llegar a 0 entra en pausa segura dejando el panel
  humano activo.
- Prioridad de descuento: primero `plan_credits` (el cupo del plan), solo al agotarse descuenta
  `topup_credits` ya comprados (no vencen). Las recargas nuevas ya no se venden.
- Concurrencia: usa `SELECT ... FOR UPDATE` en una transacción corta y libera el bloqueo
  ANTES de cualquier llamada de red (correo Resend o eventos WebSocket).
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.domain.entities import Conversation, CreditTransaction, Subscription, Tenant, User
from app.domain.entities.enums import (
    ConversationMode,
    CreditTransactionType,
    PlanStatus,
    SubscriptionStatus,
    TenantPlan,
    UserRole,
)
from app.infrastructure.cache.redis_client import cache_set, tenant_cache_key
from app.infrastructure.email.email_service import send_billing_email

log = logging.getLogger(__name__)

MONTHLY_PLAN_CREDITS = 20_000
ALERT_80_THRESHOLD = 4_000  # 20% restante = 80% consumido del plan base
TEXT_CREDIT_COST = 1
MULTIMODAL_CREDIT_COST = 2


@dataclass(frozen=True)
class CreditCheckResult:
    allowed: bool
    reason: Optional[str] = None
    shadow_mode: bool = False
    plan_credits: int = 0
    topup_credits: int = 0

    @property
    def total_credits(self) -> int:
        return self.plan_credits + self.topup_credits


@dataclass(frozen=True)
class CreditDeductResult:
    deducted: int
    plan_credits: int
    topup_credits: int
    shadow_mode: bool
    alert_80_triggered: bool = False
    alert_0_triggered: bool = False

    @property
    def total_credits(self) -> int:
        return self.plan_credits + self.topup_credits


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _recharge_url() -> str:
    return f"{settings.site_public_url.rstrip('/')}/precios"


def plan_reply_limit(plan: Any) -> int:
    features = getattr(plan, "features", None) or {}
    try:
        value = int(features.get("ai_monthly_replies") or 0)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else MONTHLY_PLAN_CREDITS


def tenant_reply_limit(db: Session, tenant_id: uuid.UUID) -> int:
    from app.application.platform.tenant_overrides import limit_override

    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    override = limit_override(tenant, "ai_monthly_replies")
    if override is not None and override > 0:
        return override
    sub = db.query(Subscription).filter(Subscription.tenant_id == tenant_id).first()
    return plan_reply_limit(sub.plan if sub is not None else None)


def remaining_alert_threshold(limit: int) -> int:
    return max(1, int(limit) * 20 // 100)


def _tenant_owner(db: Session, tenant_id: uuid.UUID) -> Optional[User]:
    return (
        db.query(User)
        .filter(
            User.tenant_id == tenant_id,
            User.role == UserRole.OWNER.value,
            User.is_active.is_(True),
        )
        .order_by(User.created_at.asc())
        .first()
    )


def _notify_credit_alert(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    business_name: str,
    kind: str,
    remaining: int,
) -> None:
    """Envía alerta por correo (Resend) y evento al panel. Siempre fuera de cualquier FOR UPDATE."""
    from app.application.realtime.realtime_service import publish_panel_event

    url = _recharge_url()
    if kind == "80":
        subject = f"Omitel · Te quedan {remaining:,} respuestas de IA".replace(",", ".")
        title = "Has consumido el 80% de tus respuestas de IA"
        paragraphs = [
            f"Tu asistente de <strong>{business_name}</strong> ya utilizó más del 80% de su bolsa mensual. "
            f"Te quedan <strong>{remaining:,}</strong> respuestas disponibles.".replace(",", "."),
            "Si necesitas más volumen, puedes subir de plan. Tus asesores siguen atendiendo desde el panel.",
        ]
        cta = "Ver planes"
        panel_event = {
            "type": "credits.low",
            "remaining": remaining,
            "message": f"Te quedan {remaining:,} respuestas de IA. Si se acaban, la IA se pausa y tus asesores siguen atendiendo.".replace(",", "."),
        }
    else:
        subject = "Omitel · Tu IA entró en pausa segura (0 respuestas)"
        title = "Tu asistente entró en pausa segura"
        paragraphs = [
            f"Se agotaron las respuestas de IA de <strong>{business_name}</strong>.",
            "<strong>No perderás ningún cliente:</strong> los mensajes siguen entrando a tu panel de chats "
            "para que tus asesores respondan manualmente sin costo adicional.",
            "Puedes subir de plan para reactivar la IA, o esperar a que se reinicie el cupo del mes.",
        ]
        cta = "Subir de plan"
        panel_event = {
            "type": "credits.exhausted",
            "remaining": 0,
            "message": "Sin respuestas de IA: el bot entró en pausa segura. Tus asesores pueden seguir atendiendo desde el panel.",
        }

    try:
        publish_panel_event(tenant_id, panel_event)
    except Exception:
        log.debug("No se pudo publicar evento de créditos tenant=%s", tenant_id, exc_info=True)

    owner = _tenant_owner(db, tenant_id)
    if owner is None or not owner.email:
        return
    try:
        send_billing_email(
            to_email=owner.email,
            subject=subject,
            title=title,
            paragraphs=paragraphs,
            cta_label=cta,
            cta_url=url,
            footer="Omitel · Aviso automático de consumo de respuestas IA.",
        )
    except Exception:
        log.warning("No se pudo enviar correo de alerta de créditos (%s) tenant=%s", kind, tenant_id, exc_info=True)


def can_process_ai(db: Session, tenant: Tenant) -> CreditCheckResult:
    """Verifica antes de invocar DeepSeek o Gemini si el tenant puede consumir IA."""
    plan_credits = max(0, int(getattr(tenant, "plan_credits", 0) or 0))
    topup_credits = max(0, int(getattr(tenant, "topup_credits", 0) or 0))

    # Sin freno: registra consumo, pero no detiene la IA.
    if not bool(getattr(tenant, "enforce_credits", False)):
        return CreditCheckResult(
            allowed=True,
            reason=None,
            shadow_mode=True,
            plan_credits=plan_credits,
            topup_credits=topup_credits,
        )

    status = (getattr(tenant, "plan_status", None) or PlanStatus.ACTIVE.value).lower()
    if status == PlanStatus.PAST_DUE.value:
        return CreditCheckResult(
            allowed=False,
            reason="Tu plan tiene un pago pendiente. Renuévalo en Mi plan para reactivar la IA.",
            shadow_mode=False,
            plan_credits=plan_credits,
            topup_credits=topup_credits,
        )
    if status == PlanStatus.PAUSED.value or (plan_credits + topup_credits) <= 0:
        return CreditCheckResult(
            allowed=False,
            reason="Te quedaste sin respuestas de IA (pausa segura). Tus asesores siguen atendiendo en el panel o puedes subir de plan.",
            shadow_mode=False,
            plan_credits=plan_credits,
            topup_credits=topup_credits,
        )

    return CreditCheckResult(
        allowed=True,
        reason=None,
        shadow_mode=False,
        plan_credits=plan_credits,
        topup_credits=topup_credits,
    )


def handle_credits_exhausted(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    reason: str,
) -> None:
    """Freno de seguridad: deja el mensaje en el panel y marca el chat para atención humana."""
    from app.application.platform.incidents import record_incident
    from app.application.realtime.realtime_service import (
        publish_conversation_updated,
        publish_panel_event,
    )

    changed = False
    if conversation.mode != ConversationMode.MANUAL.value:
        conversation.mode = ConversationMode.MANUAL.value
        changed = True
    if (conversation.unread_count or 0) < 1:
        conversation.unread_count = 1
        changed = True
    if changed:
        db.flush()

    record_incident(
        tenant.id,
        "system.ai_credits_exhausted",
        reason,
        throttle_seconds=6 * 3600,
    )
    try:
        publish_conversation_updated(tenant, conversation)
        publish_panel_event(
            tenant.id,
            {
                "type": "ai.error",
                "conversation_id": str(conversation.id),
                "error": reason,
                "credits_exhausted": True,
            },
        )
    except Exception:
        log.debug("No se pudo publicar aviso de pausa segura conv=%s", conversation.id, exc_info=True)


def deduct_credits(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    amount: int,
    description: str,
    tx_type: str = CreditTransactionType.AI_USAGE.value,
    commit: bool = True,
) -> CreditDeductResult:
    """Descuenta créditos con bloqueo corto `FOR UPDATE` y prioridad `plan_credits` -> `topup_credits`.

    Cuando `enforce_credits` es False (Modo Legado):
    - Registra el consumo real en `credit_transactions` (shadow mode).
    - Nunca pasa `plan_status` a `paused` ni envía correos de alerta.
    """
    cost = max(1, int(amount))
    tenant = (
        db.query(Tenant)
        .filter(Tenant.id == tenant_id)
        .with_for_update()
        .first()
    )
    if tenant is None:
        return CreditDeductResult(deducted=0, plan_credits=0, topup_credits=0, shadow_mode=False)

    shadow = not bool(tenant.enforce_credits)
    plan_before = max(0, int(tenant.plan_credits or 0))
    topup_before = max(0, int(tenant.topup_credits or 0))
    alert_threshold = remaining_alert_threshold(tenant_reply_limit(db, tenant.id))

    # Prioridad: primero plan_credits (vencen al mes), luego topup_credits (no vencen).
    from_plan = min(plan_before, cost)
    remaining = cost - from_plan
    from_topup = min(topup_before, remaining) if (not shadow and remaining > 0) else 0

    tenant.plan_credits = plan_before - from_plan
    tenant.topup_credits = topup_before - from_topup
    total_after = tenant.plan_credits + tenant.topup_credits

    tx = CreditTransaction(
        tenant_id=tenant.id,
        type=tx_type,
        amount=-cost,
        balance_after=total_after,
        description=description[:255],
    )
    db.add(tx)

    send_80 = False
    send_0 = False
    if not shadow:
        if total_after <= 0:
            if not tenant.alert_0_sent:
                tenant.alert_0_sent = True
                tenant.alert_80_sent = True
                send_0 = True
            if tenant.plan_status == PlanStatus.ACTIVE.value:
                tenant.plan_status = PlanStatus.PAUSED.value
        elif total_after <= alert_threshold and not tenant.alert_80_sent:
            tenant.alert_80_sent = True
            send_80 = True

    business_name = tenant.business_name
    # Liberamos el row lock `FOR UPDATE` ANTES de cualquier llamada HTTP (Resend / WS).
    if commit:
        db.commit()
    else:
        db.flush()

    if send_0:
        _notify_credit_alert(
            db,
            tenant_id=tenant_id,
            business_name=business_name,
            kind="0",
            remaining=0,
        )
    elif send_80:
        _notify_credit_alert(
            db,
            tenant_id=tenant_id,
            business_name=business_name,
            kind="80",
            remaining=total_after,
        )

    return CreditDeductResult(
        deducted=cost,
        plan_credits=tenant.plan_credits,
        topup_credits=tenant.topup_credits,
        shadow_mode=shadow,
        alert_80_triggered=send_80,
        alert_0_triggered=send_0,
    )


def _reserve_key(reservation_key: str) -> str:
    return f"ai:credit-reserve:{reservation_key}"


def reserve_credits(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    amount: int,
    description: str,
    reservation_key: str,
) -> CreditCheckResult:
    """Bloquea la fila del negocio y descuenta ANTES de llamar al modelo.

    El candado se suelta en el commit, antes de la llamada de red. Si esta misma
    respuesta ya reservó, no vuelve a cobrar.
    """
    from app.infrastructure.cache.redis_client import get_redis

    cost = max(1, int(amount))
    marker = _reserve_key(reservation_key)

    def _already_reserved() -> bool:
        try:
            return bool(get_redis().get(marker))
        except Exception:
            return False

    if _already_reserved():
        tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
        if tenant is None:
            return CreditCheckResult(allowed=False, reason="Negocio no encontrado")
        return can_process_ai(db, tenant)

    tenant = (
        db.query(Tenant)
        .filter(Tenant.id == tenant_id)
        .with_for_update()
        .first()
    )
    if tenant is None:
        return CreditCheckResult(allowed=False, reason="Negocio no encontrado")

    # Otro worker pudo reservar mientras esperábamos el candado.
    if _already_reserved():
        db.commit()
        return can_process_ai(db, tenant)

    check = can_process_ai(db, tenant)
    if not check.allowed:
        db.commit()
        return check

    result = deduct_credits(
        db,
        tenant_id=tenant_id,
        amount=cost,
        description=f"Reserva {reservation_key}: {description}"[:255],
        commit=True,
    )
    try:
        get_redis().set(marker, str(result.deducted), ex=6 * 3600)
    except Exception:
        log.warning("No se pudo marcar la reserva de crédito %s", reservation_key, exc_info=True)
    return CreditCheckResult(
        allowed=True,
        shadow_mode=result.shadow_mode,
        plan_credits=result.plan_credits,
        topup_credits=result.topup_credits,
    )


def refund_reserved_credits(db: Session, *, tenant_id: uuid.UUID, reservation_key: str) -> None:
    """Devuelve el crédito si la respuesta reservada no llegó a salir."""
    from app.infrastructure.cache.redis_client import get_redis

    marker = _reserve_key(reservation_key)
    try:
        raw = get_redis().get(marker)
    except Exception:
        raw = None
    if not raw:
        return
    amount = max(0, int(raw))
    if amount <= 0:
        return

    tenant = (
        db.query(Tenant)
        .filter(Tenant.id == tenant_id)
        .with_for_update()
        .first()
    )
    if tenant is None:
        return
    tenant.plan_credits = max(0, int(tenant.plan_credits or 0)) + amount
    if tenant.plan_status == PlanStatus.PAUSED.value and (tenant.plan_credits + max(0, int(tenant.topup_credits or 0))) > 0:
        tenant.plan_status = PlanStatus.ACTIVE.value
    db.add(
        CreditTransaction(
            tenant_id=tenant.id,
            type=CreditTransactionType.MANUAL_ADJUSTMENT.value,
            amount=amount,
            balance_after=max(0, int(tenant.plan_credits or 0)) + max(0, int(tenant.topup_credits or 0)),
            description=f"Devolución reserva {reservation_key}"[:255],
        )
    )
    db.commit()
    try:
        get_redis().delete(marker)
    except Exception:
        log.warning("No se pudo limpiar la reserva %s", reservation_key, exc_info=True)


def credit_reservation_open(reservation_key: str) -> bool:
    from app.infrastructure.cache.redis_client import get_redis

    try:
        return bool(get_redis().get(_reserve_key(reservation_key)))
    except Exception:
        return False


def confirm_reserved_credits(reservation_key: str) -> None:
    """La respuesta salió: la reserva ya cobrada se queda."""
    from app.infrastructure.cache.redis_client import get_redis

    try:
        get_redis().delete(_reserve_key(reservation_key))
    except Exception:
        log.debug("No se pudo confirmar la reserva %s", reservation_key, exc_info=True)


def add_topup_credits(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    credits: int,
    description: str,
    tx_type: str = CreditTransactionType.TOPUP_PURCHASE.value,
) -> Optional[Tenant]:
    """Suma créditos prepago (no vencen) y reactiva la IA al instante si estaba en pausa por saldo."""
    added = int(credits)
    if added == 0:
        return db.get(Tenant, tenant_id)

    tenant = (
        db.query(Tenant)
        .filter(Tenant.id == tenant_id)
        .with_for_update()
        .first()
    )
    if tenant is None:
        return None

    tenant.topup_credits = max(0, int(tenant.topup_credits or 0) + added)
    total_after = max(0, int(tenant.plan_credits or 0)) + tenant.topup_credits

    if added > 0:
        if total_after > 0:
            tenant.alert_0_sent = False
            if tenant.plan_status == PlanStatus.PAUSED.value:
                tenant.plan_status = PlanStatus.ACTIVE.value
        if total_after > remaining_alert_threshold(tenant_reply_limit(db, tenant.id)):
            tenant.alert_80_sent = False

    db.add(
        CreditTransaction(
            tenant_id=tenant.id,
            type=tx_type,
            amount=added,
            balance_after=total_after,
            description=description[:255],
        )
    )
    db.flush()
    return tenant


def reset_monthly_plan_credits(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    description: str = "Reinicio mensual de créditos del plan",
    credits: Optional[int] = None,
    next_reset_at: Optional[datetime] = None,
) -> Optional[Tenant]:
    """Reinicia el cupo del plan (no acumulable) conservando intactos los `topup_credits`."""
    tenant = (
        db.query(Tenant)
        .filter(Tenant.id == tenant_id)
        .with_for_update()
        .first()
    )
    if tenant is None:
        return None

    if credits is None:
        credits = tenant_reply_limit(db, tenant_id)
    tenant.plan_credits = int(credits)
    tenant.alert_80_sent = False
    tenant.alert_0_sent = False
    if tenant.plan_status == PlanStatus.PAUSED.value:
        tenant.plan_status = PlanStatus.ACTIVE.value
    if next_reset_at is not None:
        tenant.credits_reset_at = next_reset_at

    total_after = tenant.plan_credits + max(0, int(tenant.topup_credits or 0))
    db.add(
        CreditTransaction(
            tenant_id=tenant.id,
            type=CreditTransactionType.MONTHLY_RESET.value,
            amount=int(credits),
            balance_after=total_after,
            description=description[:255],
        )
    )
    db.flush()
    return tenant


def apply_paid_plan_quota(
    db: Session,
    *,
    tenant: Tenant,
    plan: Any,
    description: str,
    next_reset_at: Optional[datetime] = None,
    legacy: bool = False,
) -> None:
    """Al pagar: cupo del plan elegido y freno de créditos encendido."""
    from app.application.platform.tenant_overrides import limit_override

    tenant.enforce_credits = True
    override = limit_override(tenant, "ai_monthly_replies")
    reset_monthly_plan_credits(
        db,
        tenant_id=tenant.id,
        description=description,
        credits=override if override is not None and override > 0 else plan_reply_limit(plan),
        next_reset_at=next_reset_at,
    )


def sweep_credit_cycles(db: Session, now: Optional[datetime] = None) -> dict[str, int]:
    """Cron diario/periódico (idempotente):
    1. Reinicia `plan_credits` a 20.000 cada 30 días para planes activos (trimestrales/anuales)
       mientras su `current_period_end` siga vigente.
    2. Marca como `past_due` a clientes con `enforce_credits=True` cuyo periodo (+ gracia) venció.
       Jamás marca `past_due` a clientes en Modo Legado (`enforce_credits=False`).
    """
    now = now or datetime.now(timezone.utc)
    reset_count = 0
    past_due_count = 0

    # 1. Reinicio mensual de créditos para planes activos vigentes (ej. trimestral / anual).
    due_resets = (
        db.query(Tenant.id)
        .filter(
            Tenant.plan_status.in_([PlanStatus.ACTIVE.value, PlanStatus.PAUSED.value]),
            Tenant.credits_reset_at.isnot(None),
            Tenant.credits_reset_at <= now,
        )
        .all()
    )
    for (tid,) in due_resets:
        tenant = db.query(Tenant).filter(Tenant.id == tid).with_for_update().first()
        if tenant is None or tenant.credits_reset_at is None:
            continue
        reset_at = _aware(tenant.credits_reset_at)
        if reset_at > now:
            continue
        # Si ya venció el periodo completo (y no es sin vencimiento), no se reinician créditos gratis.
        if tenant.current_period_end is not None and _aware(tenant.current_period_end) <= now:
            continue
        while reset_at <= now:
            reset_at += timedelta(days=30)
        limit = tenant_reply_limit(db, tenant.id)
        tenant.plan_credits = limit
        tenant.alert_80_sent = False
        tenant.alert_0_sent = False
        tenant.credits_reset_at = reset_at
        if tenant.plan_status == PlanStatus.PAUSED.value:
            tenant.plan_status = PlanStatus.ACTIVE.value
        total_after = tenant.plan_credits + max(0, int(tenant.topup_credits or 0))
        db.add(
            CreditTransaction(
                tenant_id=tenant.id,
                type=CreditTransactionType.MONTHLY_RESET.value,
                amount=limit,
                balance_after=total_after,
                description="Reinicio mensual automático de créditos del plan",
            )
        )
        db.commit()
        reset_count += 1
        log.info("Créditos mensuales reiniciados tenant=%s próximo=%s", tenant.id, reset_at.isoformat())

    # 2. Vencimiento de planes vencidos (solo enforce_credits=True).
    cutoff = now - timedelta(days=settings.subscription_grace_days)
    overdue_ids = (
        db.query(Tenant.id)
        .filter(
            Tenant.enforce_credits.is_(True),
            Tenant.plan_status.in_([PlanStatus.ACTIVE.value, PlanStatus.PAUSED.value]),
            Tenant.current_period_end.isnot(None),
            Tenant.current_period_end < cutoff,
        )
        .all()
    )
    for (tid,) in overdue_ids:
        tenant = db.query(Tenant).filter(Tenant.id == tid).with_for_update().first()
        if tenant is None or not tenant.enforce_credits or tenant.current_period_end is None:
            continue
        if _aware(tenant.current_period_end) >= cutoff:
            continue
        tenant.plan_status = PlanStatus.PAST_DUE.value
        tenant.plan = TenantPlan.SUSPENDED.value
        sub = db.query(Subscription).filter(Subscription.tenant_id == tenant.id).first()
        if sub is not None and sub.status == SubscriptionStatus.ACTIVE.value:
            sub.status = SubscriptionStatus.PAST_DUE.value
        db.commit()
        cache_set(tenant_cache_key(str(tenant.id), "plan"), tenant.plan, ttl_seconds=900)
        past_due_count += 1
        log.info("Plan marcado past_due por vencimiento tenant=%s", tenant.id)

    return {"monthly_resets": reset_count, "past_due": past_due_count}


def monthly_usage_count(db: Session, tenant_id: uuid.UUID, now: Optional[datetime] = None) -> int:
    """Créditos consumidos en los últimos 30 días (útil también en shadow mode)."""
    since = (now or datetime.now(timezone.utc)) - timedelta(days=30)
    total = (
        db.query(func.coalesce(func.sum(-CreditTransaction.amount), 0))
        .filter(
            CreditTransaction.tenant_id == tenant_id,
            CreditTransaction.type == CreditTransactionType.AI_USAGE.value,
            CreditTransaction.created_at >= since,
        )
        .scalar()
    )
    return int(total or 0)


def list_credit_transactions(
    db: Session, tenant_id: uuid.UUID, *, limit: int = 30
) -> list[CreditTransaction]:
    return (
        db.query(CreditTransaction)
        .filter(CreditTransaction.tenant_id == tenant_id)
        .order_by(CreditTransaction.created_at.desc())
        .limit(max(1, min(limit, 100)))
        .all()
    )


def get_credit_summary(db: Session, tenant: Tenant) -> dict[str, Any]:
    plan_credits = max(0, int(tenant.plan_credits or 0))
    topup_credits = max(0, int(tenant.topup_credits or 0))
    total = plan_credits + topup_credits
    enforce = bool(tenant.enforce_credits)
    limit = tenant_reply_limit(db, tenant.id)
    threshold = remaining_alert_threshold(limit)
    reset_at = tenant.credits_reset_at or tenant.current_period_end
    return {
        "plan_status": tenant.plan_status,
        "billing_cycle": tenant.billing_cycle,
        "current_period_end": tenant.current_period_end,
        "credits_reset_at": reset_at,
        "plan_credits": plan_credits,
        "plan_credits_limit": limit,
        "topup_credits": topup_credits,
        "total_credits": total,
        "alert_80_sent": bool(tenant.alert_80_sent),
        "enforce_credits": enforce,
        "low_balance": enforce and 0 < total <= threshold,
        "exhausted": enforce and (total <= 0 or tenant.plan_status != PlanStatus.ACTIVE.value),
        "usage_last_30d": monthly_usage_count(db, tenant.id),
    }


class CreditService:
    """Fachada orientada a objetos sobre el servicio de créditos."""

    MONTHLY_PLAN_CREDITS = MONTHLY_PLAN_CREDITS
    ALERT_80_THRESHOLD = ALERT_80_THRESHOLD
    TEXT_CREDIT_COST = TEXT_CREDIT_COST
    MULTIMODAL_CREDIT_COST = MULTIMODAL_CREDIT_COST

    can_process_ai = staticmethod(can_process_ai)
    deduct_credits = staticmethod(deduct_credits)
    handle_credits_exhausted = staticmethod(handle_credits_exhausted)
    add_topup_credits = staticmethod(add_topup_credits)
    reset_monthly_plan_credits = staticmethod(reset_monthly_plan_credits)
    sweep_credit_cycles = staticmethod(sweep_credit_cycles)
    get_credit_summary = staticmethod(get_credit_summary)
    list_credit_transactions = staticmethod(list_credit_transactions)
