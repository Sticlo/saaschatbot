"""El plan de los clientes fundadores pasa a llamarse Fundador.

Revision ID: 086
Revises: 085
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "086"
down_revision = "085"
branch_labels = None
depends_on = None

FEATURES = """{
  "ai_on_reply": true,
  "realtime_panel": true,
  "maps_scraper": true,
  "priority_support": true,
  "ai_daily_classifications": 0,
  "official_whatsapp_api": true,
  "setup_fee_cop": 0,
  "setup_fee_label": "Gratis en promoción",
  "legacy": true,
  "tier": "fundador",
  "ai_daily_replies": 0,
  "ai_monthly_replies": 20000,
  "google_calendar": true,
  "shopify": true,
  "siigo": true,
  "site_connection": true,
  "quotes": true
}"""


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE plans
            SET slug = 'fundador',
                name = 'Fundador',
                description = 'Plan de los clientes fundadores. Funciones de Escala y 20.000 respuestas al mes.',
                price_cop = 200000,
                max_team_members = 10,
                is_public = false,
                is_active = true,
                features = CAST(:features AS jsonb)
            WHERE id = 'a0000000-0000-4000-8000-000000000001'
               OR slug IN ('actual', 'fundador')
            """
        ).bindparams(features=FEATURES)
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE plans
        SET slug = 'actual',
            name = 'Plan actual',
            description = 'Condiciones vigentes de las cuentas que ya usaban Omitel.',
            max_team_members = 5
        WHERE slug = 'fundador'
        """
    )
