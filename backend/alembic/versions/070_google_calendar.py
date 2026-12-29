"""calendario de Google y enlace de Meet en las citas

Revision ID: 070
Revises: 069
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "070"
down_revision = "069"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenant_profiles", sa.Column("google_calendar_refresh_token", sa.Text(), nullable=True))
    op.add_column("tenant_profiles", sa.Column("google_calendar_email", sa.String(255), nullable=True))
    op.add_column(
        "tenant_profiles",
        sa.Column("google_calendar_meet", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("appointments", sa.Column("google_event_id", sa.String(128), nullable=True))


def downgrade() -> None:
    op.drop_column("appointments", "google_event_id")
    op.drop_column("tenant_profiles", "google_calendar_meet")
    op.drop_column("tenant_profiles", "google_calendar_email")
    op.drop_column("tenant_profiles", "google_calendar_refresh_token")
