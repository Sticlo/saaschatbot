"""color por usuario y dueño del chat (marcado suave)

Revision ID: 062
Revises: 061
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "062"
down_revision = "061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("color", sa.String(length=7), nullable=True))
    op.add_column(
        "conversations",
        sa.Column("assigned_user_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_conversations_assigned_user_id",
        "conversations",
        "users",
        ["assigned_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_conversations_assigned_user_id",
        "conversations",
        ["assigned_user_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_conversations_assigned_user_id", table_name="conversations")
    op.drop_constraint("fk_conversations_assigned_user_id", "conversations", type_="foreignkey")
    op.drop_column("conversations", "assigned_user_id")
    op.drop_column("users", "color")
