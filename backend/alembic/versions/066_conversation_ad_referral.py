"""origen de chats que llegan desde un anuncio de clic a WhatsApp

Revision ID: 066
Revises: 065
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "066"
down_revision = "065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("ad_source_id", sa.String(length=80), nullable=True))
    op.add_column("conversations", sa.Column("ad_source_type", sa.String(length=20), nullable=True))
    op.add_column("conversations", sa.Column("ad_headline", sa.String(length=200), nullable=True))
    op.add_column("conversations", sa.Column("ad_body", sa.String(length=500), nullable=True))
    op.add_column("conversations", sa.Column("ad_source_url", sa.String(length=500), nullable=True))
    op.add_column("conversations", sa.Column("ad_ctwa_clid", sa.String(length=200), nullable=True))
    op.add_column("conversations", sa.Column("ad_referred_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_conversations_ad_source_id", "conversations", ["ad_source_id"])


def downgrade() -> None:
    op.drop_index("ix_conversations_ad_source_id", table_name="conversations")
    op.drop_column("conversations", "ad_referred_at")
    op.drop_column("conversations", "ad_ctwa_clid")
    op.drop_column("conversations", "ad_source_url")
    op.drop_column("conversations", "ad_body")
    op.drop_column("conversations", "ad_headline")
    op.drop_column("conversations", "ad_source_type")
    op.drop_column("conversations", "ad_source_id")
