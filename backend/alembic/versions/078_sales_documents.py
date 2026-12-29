"""Cotizador y recibos del plan Pro.

Revision ID: 078
Revises: 077
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "078"
down_revision = "077"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenant_profiles", sa.Column("quote_nit", sa.String(40), nullable=False, server_default=""))
    op.add_column("tenant_profiles", sa.Column("quote_phone", sa.String(40), nullable=False, server_default=""))
    op.add_column("tenant_profiles", sa.Column("quote_address", sa.String(200), nullable=False, server_default=""))
    op.create_table(
        "sales_documents",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("number", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column(
            "conversation_id",
            UUID(as_uuid=True),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "order_id",
            UUID(as_uuid=True),
            sa.ForeignKey("orders.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("client_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("client_phone", sa.String(64), nullable=False, server_default=""),
        sa.Column("items", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("total_cop", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_label", sa.String(300), nullable=False, server_default=""),
        sa.Column("payment_label", sa.String(300), nullable=False, server_default=""),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_id", "number", name="uq_sales_documents_tenant_number"),
    )
    op.create_index("ix_sales_documents_tenant_id", "sales_documents", ["tenant_id"])
    op.create_index("ix_sales_documents_order_id", "sales_documents", ["order_id"])
    op.execute(
        "UPDATE plans SET features = COALESCE(features, '{}'::jsonb) || '{\"quotes\": true}'::jsonb "
        "WHERE slug IN ('pro', 'escala', 'actual')"
    )
    op.execute(
        "UPDATE plans SET features = COALESCE(features, '{}'::jsonb) || '{\"quotes\": false}'::jsonb "
        "WHERE slug = 'basico'"
    )


def downgrade() -> None:
    op.execute("UPDATE plans SET features = features - 'quotes'")
    op.drop_index("ix_sales_documents_order_id", table_name="sales_documents")
    op.drop_index("ix_sales_documents_tenant_id", table_name="sales_documents")
    op.drop_table("sales_documents")
    op.drop_column("tenant_profiles", "quote_address")
    op.drop_column("tenant_profiles", "quote_phone")
    op.drop_column("tenant_profiles", "quote_nit")
