"""calendario propio de Omitel en la cuenta de Google del negocio

Revision ID: 071
Revises: 070
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "071"
down_revision = "070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenant_profiles", sa.Column("google_calendar_id", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("tenant_profiles", "google_calendar_id")
