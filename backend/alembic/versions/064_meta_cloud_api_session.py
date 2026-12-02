"""Campos Meta Cloud API en whatsapp_sessions (provider dual-run)

Revision ID: 064
Revises: 063
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "064"
down_revision = "063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_sessions",
        sa.Column(
            "provider",
            sa.String(length=20),
            nullable=False,
            server_default="evolution",
        ),
    )
    op.add_column(
        "whatsapp_sessions",
        sa.Column("meta_phone_number_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "whatsapp_sessions",
        sa.Column("meta_waba_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "whatsapp_sessions",
        sa.Column("meta_access_token", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_whatsapp_sessions_meta_phone_number_id",
        "whatsapp_sessions",
        ["meta_phone_number_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_whatsapp_sessions_meta_phone_number_id", table_name="whatsapp_sessions")
    op.drop_column("whatsapp_sessions", "meta_access_token")
    op.drop_column("whatsapp_sessions", "meta_waba_id")
    op.drop_column("whatsapp_sessions", "meta_phone_number_id")
    op.drop_column("whatsapp_sessions", "provider")
