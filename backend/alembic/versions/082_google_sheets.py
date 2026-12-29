"""Hoja de Google con los pedidos listos para facturar.

Revision ID: 082
Revises: 081
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "082"
down_revision = "081"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenant_profiles", sa.Column("google_sheets_refresh_token", sa.Text(), nullable=True))
    op.add_column("tenant_profiles", sa.Column("google_sheets_email", sa.String(255), nullable=True))
    op.add_column("tenant_profiles", sa.Column("google_sheets_id", sa.String(128), nullable=True))


def downgrade() -> None:
    op.drop_column("tenant_profiles", "google_sheets_id")
    op.drop_column("tenant_profiles", "google_sheets_email")
    op.drop_column("tenant_profiles", "google_sheets_refresh_token")
