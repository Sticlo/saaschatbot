"""Marca del negocio en la cotización: nombre comercial, frase y logo.

Revision ID: 080
Revises: 079
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "080"
down_revision = "079"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenant_profiles", sa.Column("quote_name", sa.String(120), nullable=False, server_default=""))
    op.add_column("tenant_profiles", sa.Column("quote_tagline", sa.String(160), nullable=False, server_default=""))
    op.add_column("tenant_profiles", sa.Column("quote_logo_path", sa.String(255), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("tenant_profiles", "quote_logo_path")
    op.drop_column("tenant_profiles", "quote_tagline")
    op.drop_column("tenant_profiles", "quote_name")
