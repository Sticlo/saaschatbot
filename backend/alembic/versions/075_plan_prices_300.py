"""Sube los precios públicos: Básico 300.000, Pro 369.000 y Escala 459.000.

El plan actual de los clientes vigentes sigue en 200.000.

Revision ID: 075
Revises: 074
"""

from __future__ import annotations

from alembic import op

revision = "075"
down_revision = "074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE plans SET price_cop = 300000, price_usd_cents = 8900 WHERE slug = 'basico'")
    op.execute("UPDATE plans SET price_cop = 369000, price_usd_cents = 10900 WHERE slug = 'pro'")
    op.execute("UPDATE plans SET price_cop = 459000, price_usd_cents = 13600 WHERE slug = 'escala'")
    op.execute("UPDATE plans SET price_cop = 200000 WHERE slug = 'actual'")


def downgrade() -> None:
    op.execute("UPDATE plans SET price_cop = 249000, price_usd_cents = 7400 WHERE slug = 'basico'")
    op.execute("UPDATE plans SET price_cop = 329000, price_usd_cents = 9700 WHERE slug = 'pro'")
    op.execute("UPDATE plans SET price_cop = 419000, price_usd_cents = 12400 WHERE slug = 'escala'")
    op.execute("UPDATE plans SET price_cop = 200000 WHERE slug = 'actual'")
