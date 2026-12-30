"""Cotizadores guardados, datos del cliente y archivos de la cotización.

Revision ID: 084
Revises: 083
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "084"
down_revision = "083"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "quote_profiles",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("pricing", sa.String(16), nullable=False, server_default="inventory"),
        sa.Column("fields", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("price_lines", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("use_chat", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_quote_profiles_tenant_id", "quote_profiles", ["tenant_id"])
    op.add_column(
        "sales_documents",
        sa.Column(
            "profile_id",
            UUID(as_uuid=True),
            sa.ForeignKey("quote_profiles.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_sales_documents_profile_id", "sales_documents", ["profile_id"])
    op.add_column(
        "sales_documents",
        sa.Column("client_fields", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column(
        "sales_documents",
        sa.Column("attachments", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("sales_documents", "attachments")
    op.drop_column("sales_documents", "client_fields")
    op.drop_index("ix_sales_documents_profile_id", table_name="sales_documents")
    op.drop_column("sales_documents", "profile_id")
    op.drop_index("ix_quote_profiles_tenant_id", table_name="quote_profiles")
    op.drop_table("quote_profiles")
