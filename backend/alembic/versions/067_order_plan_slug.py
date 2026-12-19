"""plan elegido en cada orden y plan actual de los clientes viejos

Revision ID: 067
Revises: 066
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "067"
down_revision = "066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("payment_orders", sa.Column("plan_slug", sa.String(length=40), nullable=True))
    # El UUID fijo era el plan público `pro`. Las suscripciones actuales siguen apuntando a él.
    op.execute(
        """
        UPDATE plans
        SET slug = 'actual',
            name = 'Plan actual',
            price_cop = 200000,
            is_public = false
        WHERE id = 'a0000000-0000-4000-8000-000000000001'
          AND slug IN ('pro', 'actual')
        """
    )


def downgrade() -> None:
    op.drop_column("payment_orders", "plan_slug")
