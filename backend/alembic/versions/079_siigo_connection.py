"""Siigo en Escala: conexión de facturación y facturas emitidas desde un pedido pagado.

Revision ID: 079
Revises: 078
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "079"
down_revision = "078"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenant_profiles", sa.Column("siigo_connection", postgresql.JSONB(), nullable=True))
    op.create_table(
        "siigo_invoices",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("orders.id", ondelete="SET NULL"), nullable=True),
        sa.Column("siigo_id", sa.String(length=64), nullable=False),
        sa.Column("number", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("stamp_status", sa.String(length=24), nullable=False, server_default=""),
        sa.Column("cufe", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("stamp_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("customer_identification", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("total_cop", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_siigo_invoices_tenant", "siigo_invoices", ["tenant_id"])
    op.create_index("ix_siigo_invoices_order", "siigo_invoices", ["order_id"], unique=True)
    op.execute(
        "UPDATE plans SET features = COALESCE(features, '{}'::jsonb) || '{\"siigo\": true}'::jsonb "
        "WHERE slug = 'escala'"
    )
    op.execute(
        "UPDATE plans SET features = COALESCE(features, '{}'::jsonb) || '{\"siigo\": false}'::jsonb "
        "WHERE slug IN ('basico', 'pro', 'actual')"
    )


def downgrade() -> None:
    op.execute("UPDATE plans SET features = features - 'siigo'")
    op.drop_index("ix_siigo_invoices_order", table_name="siigo_invoices")
    op.drop_index("ix_siigo_invoices_tenant", table_name="siigo_invoices")
    op.drop_table("siigo_invoices")
    op.drop_column("tenant_profiles", "siigo_connection")
