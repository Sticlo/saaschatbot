"""enlace de la llamada en la cita y sala propia de quien atiende

Revision ID: 069
Revises: 068
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "069"
down_revision = "068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("appointments", sa.Column("meeting_url", sa.String(500), nullable=True))
    op.add_column("staff_members", sa.Column("meeting_url", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("staff_members", "meeting_url")
    op.drop_column("appointments", "meeting_url")
