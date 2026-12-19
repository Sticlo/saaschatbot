from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.entities.enums import PaymentOrderStatus
from app.infrastructure.persistence.database import Base


class CreditTransaction(Base):
    """Historial auditable de consumo de IA, reinicios mensuales y recargas prepago."""

    __tablename__ = "credit_transactions"
    __table_args__ = (
        Index("ix_credit_transactions_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 'monthly_reset' | 'topup_purchase' | 'ai_usage' | 'manual_adjustment'
    type: Mapped[str] = mapped_column(String(30), nullable=False)
    # Positivo para abonos/reinicios/recargas, negativo para consumo de IA.
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PaymentOrder(Base):
    """Órdenes de pago en Wompi para suscripciones por ciclo y paquetes de recarga prepago."""

    __tablename__ = "payment_orders"
    __table_args__ = (
        Index("ix_payment_orders_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    reference: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    # 'subscription_monthly' | 'subscription_quarterly' | 'subscription_annual' | 'topup_10k' | 'topup_20k' | 'topup_50k'
    concept: Mapped[str] = mapped_column(String(40), nullable=False)
    plan_slug: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    amount_cop: Mapped[int] = mapped_column(Integer, nullable=False)
    credits_to_add: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=PaymentOrderStatus.PENDING.value, server_default=PaymentOrderStatus.PENDING.value
    )
    gateway_tx_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    customer_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    failure_reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
