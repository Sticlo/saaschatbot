"""Diferencia los asesores por plan: Básico 2, Pro 5 y Escala 10.

Revision ID: 073
Revises: 072
"""

from __future__ import annotations

from alembic import op

revision = "073"
down_revision = "072"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE plans SET max_team_members = 2 WHERE slug = 'basico'")
    op.execute("UPDATE plans SET max_team_members = 5 WHERE slug = 'pro'")
    op.execute("UPDATE plans SET max_team_members = 10 WHERE slug = 'escala'")
    op.execute("UPDATE plans SET max_team_members = 5 WHERE slug = 'actual'")


def downgrade() -> None:
    op.execute(
        "UPDATE plans SET max_team_members = 5 WHERE slug IN ('basico', 'pro', 'escala', 'actual')"
    )
