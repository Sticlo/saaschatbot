"""Sube los precios públicos: Básico 249.000, Pro 329.000 y Escala 419.000.

El plan actual de los clientes vigentes sigue en 200.000.

Revision ID: 074
Revises: 073
"""

from __future__ import annotations

from alembic import op

revision = "074"
down_revision = "073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE plans SET price_cop = 249000, price_usd_cents = 7400 WHERE slug = 'basico'")
    op.execute("UPDATE plans SET price_cop = 329000, price_usd_cents = 9700 WHERE slug = 'pro'")
    op.execute("UPDATE plans SET price_cop = 419000, price_usd_cents = 12400 WHERE slug = 'escala'")
    op.execute("UPDATE plans SET price_cop = 200000 WHERE slug = 'actual'")


def downgrade() -> None:
    op.execute("UPDATE plans SET price_cop = 199000, price_usd_cents = 5000 WHERE slug = 'basico'")
    op.execute("UPDATE plans SET price_cop = 290000, price_usd_cents = 7300 WHERE slug = 'pro'")
    op.execute("UPDATE plans SET price_cop = 390000, price_usd_cents = 9800 WHERE slug = 'escala'")
    op.execute("UPDATE plans SET price_cop = 200000 WHERE slug = 'actual'")
