"""bloquea el número WhatsApp del negocio (no se puede vincular otro celular)

Revision ID: 063
Revises: 062
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "063"
down_revision = "062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("whatsapp_phone_lock", sa.String(length=20), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tenants", "whatsapp_phone_lock")
