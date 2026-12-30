"""Buzón de la empresa para avisar ventas cerradas.

Revision ID: 085
Revises: 084
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "085"
down_revision = "084"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tenant_profiles",
        sa.Column("mail_provider", sa.String(20), nullable=False, server_default=""),
    )
    op.add_column(
        "tenant_profiles",
        sa.Column("mail_from", sa.String(180), nullable=False, server_default=""),
    )
    op.add_column(
        "tenant_profiles",
        sa.Column("mail_username", sa.String(180), nullable=False, server_default=""),
    )
    op.add_column(
        "tenant_profiles",
        sa.Column("mail_host", sa.String(180), nullable=False, server_default=""),
    )
    op.add_column(
        "tenant_profiles",
        sa.Column("mail_port", sa.Integer(), nullable=False, server_default="587"),
    )
    op.add_column("tenant_profiles", sa.Column("mail_password", sa.Text(), nullable=True))
    op.add_column(
        "tenant_profiles",
        sa.Column("mail_mode", sa.String(12), nullable=False, server_default="manual"),
    )
    op.add_column(
        "tenant_profiles",
        sa.Column("mail_recipients", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column(
        "tenant_profiles",
        sa.Column("mail_last_error", sa.String(240), nullable=True),
    )
    op.add_column(
        "orders",
        sa.Column("mail_notice_sent_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("orders", "mail_notice_sent_at")
    op.drop_column("tenant_profiles", "mail_last_error")
    op.drop_column("tenant_profiles", "mail_recipients")
    op.drop_column("tenant_profiles", "mail_mode")
    op.drop_column("tenant_profiles", "mail_password")
    op.drop_column("tenant_profiles", "mail_port")
    op.drop_column("tenant_profiles", "mail_host")
    op.drop_column("tenant_profiles", "mail_username")
    op.drop_column("tenant_profiles", "mail_from")
    op.drop_column("tenant_profiles", "mail_provider")
