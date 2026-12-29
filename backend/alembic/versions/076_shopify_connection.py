"""Shopify en Escala: conexión de la tienda e inventario traído de allá.

Revision ID: 076
Revises: 075
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "076"
down_revision = "075"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenant_profiles", sa.Column("shopify_connection", postgresql.JSONB(), nullable=True))
    op.add_column("products", sa.Column("external_id", sa.String(length=80), nullable=True))
    op.create_index("ix_products_tenant_external", "products", ["tenant_id", "external_id"], unique=True)
    op.execute(
        "UPDATE plans SET features = COALESCE(features, '{}'::jsonb) || '{\"shopify\": true}'::jsonb "
        "WHERE slug = 'escala'"
    )
    op.execute(
        "UPDATE plans SET features = COALESCE(features, '{}'::jsonb) || '{\"shopify\": false}'::jsonb "
        "WHERE slug IN ('basico', 'pro', 'actual')"
    )


def downgrade() -> None:
    op.execute("UPDATE plans SET features = features - 'shopify'")
    op.drop_index("ix_products_tenant_external", table_name="products")
    op.drop_column("products", "external_id")
    op.drop_column("tenant_profiles", "shopify_connection")
