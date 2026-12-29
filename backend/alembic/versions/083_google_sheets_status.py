"""Estado de la última sincronización con Google Sheets.

Revision ID: 083
Revises: 082
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "083"
down_revision = "082"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenant_profiles", sa.Column("google_sheets_last_error", sa.String(240), nullable=True))
    op.add_column(
        "tenant_profiles",
        sa.Column("google_sheets_synced_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tenant_profiles", "google_sheets_synced_at")
    op.drop_column("tenant_profiles", "google_sheets_last_error")
