"""Sistema de suscripción por ciclo + bolsa de créditos prepago (Modo Legado para clientes actuales)

Revision ID: 065
Revises: 064
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "065"
down_revision = "064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Columnas en tenants (nuevos registros nacen con enforce_credits = true)
    op.add_column(
        "tenants",
        sa.Column("plan_status", sa.String(length=20), nullable=False, server_default="active"),
    )
    op.add_column(
        "tenants",
        sa.Column("billing_cycle", sa.String(length=20), nullable=False, server_default="monthly"),
    )
    op.add_column(
        "tenants",
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "tenants",
        sa.Column("credits_reset_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "tenants",
        sa.Column("plan_credits", sa.Integer(), nullable=False, server_default="20000"),
    )
    op.add_column(
        "tenants",
        sa.Column("topup_credits", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "tenants",
        sa.Column("alert_80_sent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "tenants",
        sa.Column("alert_0_sent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "tenants",
        sa.Column("enforce_credits", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )

    # Backfill OBLIGATORIO (Cero impacto en clientes actuales - Modo Legado / Shadow Mode):
    # Todos los tenants existentes arrancan activos con 20.000 créditos y enforce_credits = false.
    op.execute(
        sa.text(
            """
            UPDATE tenants
            SET plan_status = 'active',
                plan_credits = 20000,
                topup_credits = 0,
                billing_cycle = 'monthly',
                alert_80_sent = false,
                alert_0_sent = false,
                enforce_credits = false
            """
        )
    )
    # Sincroniza current_period_end desde subscriptions cuando exista.
    op.execute(
        sa.text(
            """
            UPDATE tenants t
            SET current_period_end = s.current_period_end,
                credits_reset_at = COALESCE(s.current_period_end, now() + interval '30 days')
            FROM subscriptions s
            WHERE s.tenant_id = t.id
            """
        )
    )

    # Tabla credit_transactions (historial / auditoría)
    op.create_table(
        "credit_transactions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("type", sa.String(length=30), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.Integer(), nullable=True),
        sa.Column("description", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_credit_transactions_tenant_id", "credit_transactions", ["tenant_id"])
    op.create_index(
        "ix_credit_transactions_tenant_created",
        "credit_transactions",
        ["tenant_id", "created_at"],
    )

    # Tabla payment_orders (Wompi suscripciones por ciclo + recargas prepago)
    op.create_table(
        "payment_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reference", sa.String(length=64), nullable=False),
        sa.Column("concept", sa.String(length=40), nullable=False),
        sa.Column("amount_cop", sa.Integer(), nullable=False),
        sa.Column("credits_to_add", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("gateway_tx_id", sa.String(length=64), nullable=True),
        sa.Column("customer_email", sa.String(length=255), nullable=True),
        sa.Column("failure_reason", sa.String(length=300), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_payment_orders_tenant_id", "payment_orders", ["tenant_id"])
    op.create_index("ix_payment_orders_reference", "payment_orders", ["reference"], unique=True)
    op.create_index(
        "ix_payment_orders_tenant_created",
        "payment_orders",
        ["tenant_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_payment_orders_tenant_created", table_name="payment_orders")
    op.drop_index("ix_payment_orders_reference", table_name="payment_orders")
    op.drop_index("ix_payment_orders_tenant_id", table_name="payment_orders")
    op.drop_table("payment_orders")

    op.drop_index("ix_credit_transactions_tenant_created", table_name="credit_transactions")
    op.drop_index("ix_credit_transactions_tenant_id", table_name="credit_transactions")
    op.drop_table("credit_transactions")

    op.drop_column("tenants", "enforce_credits")
    op.drop_column("tenants", "alert_0_sent")
    op.drop_column("tenants", "alert_80_sent")
    op.drop_column("tenants", "topup_credits")
    op.drop_column("tenants", "plan_credits")
    op.drop_column("tenants", "credits_reset_at")
    op.drop_column("tenants", "current_period_end")
    op.drop_column("tenants", "billing_cycle")
    op.drop_column("tenants", "plan_status")
