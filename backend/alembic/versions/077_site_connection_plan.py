"""Conectar la página web queda en Pro, Escala y el plan de los clientes actuales.

Revision ID: 077
Revises: 076
"""

from __future__ import annotations

from alembic import op

revision = "077"
down_revision = "076"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE plans SET features = COALESCE(features, '{}'::jsonb) || '{\"site_connection\": true}'::jsonb "
        "WHERE slug IN ('pro', 'escala', 'actual')"
    )
    op.execute(
        "UPDATE plans SET features = COALESCE(features, '{}'::jsonb) || '{\"site_connection\": false}'::jsonb "
        "WHERE slug = 'basico'"
    )


def downgrade() -> None:
    op.execute("UPDATE plans SET features = features - 'site_connection'")
