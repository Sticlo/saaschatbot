"""Enciende el freno de créditos y deja Básico en 5.000 respuestas.

Revision ID: 068
Revises: 067
"""

from __future__ import annotations

from alembic import op

revision = "068"
down_revision = "067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE tenants SET enforce_credits = true")
    op.execute(
        """
        INSERT INTO credit_transactions (id, tenant_id, type, amount, balance_after, description, created_at)
        SELECT gen_random_uuid(), t.id, 'manual_adjustment',
               5000 - t.plan_credits,
               5000 + COALESCE(t.topup_credits, 0),
               'Ajuste de cupo Básico: el saldo de respaldo 20.000 pasa a 5.000 respuestas',
               NOW()
        FROM tenants t
        JOIN subscriptions s ON s.tenant_id = t.id
        JOIN plans p ON p.id = s.plan_id
        WHERE p.slug = 'basico'
          AND t.plan_credits > 5000
          AND NOT EXISTS (
            SELECT 1 FROM credit_transactions c
            WHERE c.tenant_id = t.id
              AND c.description LIKE 'Ajuste de cupo Básico%'
          )
        """
    )
    op.execute(
        """
        UPDATE tenants t
        SET plan_credits = 5000
        FROM subscriptions s
        JOIN plans p ON p.id = s.plan_id
        WHERE s.tenant_id = t.id
          AND p.slug = 'basico'
          AND t.plan_credits > 5000
        """
    )
    op.execute(
        """
        UPDATE plans
        SET features = jsonb_set(
            COALESCE(features, '{}'::jsonb),
            '{ai_daily_replies}',
            '400'::jsonb,
            true
        )
        WHERE slug IN ('basico', 'pro', 'escala')
        """
    )
    op.execute(
        """
        UPDATE plans
        SET features = jsonb_set(
            jsonb_set(COALESCE(features, '{}'::jsonb), '{ai_daily_replies}', '0'::jsonb, true),
            '{ai_monthly_replies}',
            '20000'::jsonb,
            true
        )
        WHERE slug = 'actual'
        """
    )


def downgrade() -> None:
    # El saldo anterior no se reconstruye: el ajuste queda en credit_transactions.
    op.execute("UPDATE tenants SET enforce_credits = false")
