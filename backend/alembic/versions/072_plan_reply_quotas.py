"""Sube el cupo mínimo a 20.000 respuestas y alinea Pro y Escala.

Revision ID: 072
Revises: 071
"""

from __future__ import annotations

from alembic import op

revision = "072"
down_revision = "071"
branch_labels = None
depends_on = None

_PLANS = (
    (
        "basico",
        "La IA atiende tu WhatsApp, agenda citas y te avisa cuando alguien quiere comprar.",
        20_000,
        1_600,
        15_000,
    ),
    (
        "pro",
        "Todo lo de Básico, más Google Calendar, tu página, el cotizador y los recibos.",
        32_000,
        2_600,
        20_000,
    ),
    (
        "escala",
        "Todo lo de Pro, más conectar Shopify y Siigo, y más cupo para el equipo.",
        45_000,
        3_600,
        23_000,
    ),
)


def upgrade() -> None:
    for slug, description, monthly, daily, _delta in _PLANS:
        op.execute(
            f"""
            UPDATE plans
            SET description = '{description}',
                features = (
                    COALESCE(features, '{{}}'::jsonb)
                    - 'estimated_chats_month'
                    - 'chats_per_day_label'
                ) || jsonb_build_object(
                    'ai_monthly_replies', {monthly},
                    'ai_daily_replies', {daily}
                )
            WHERE slug = '{slug}'
            """
        )

    # Suma la diferencia del cupo y conserva lo ya consumido. No toca el plan actual.
    op.execute(
        """
        WITH bumps AS (
            SELECT
                t.id AS tenant_id,
                t.plan_credits,
                COALESCE(t.topup_credits, 0) AS topup_credits,
                CASE p.slug
                    WHEN 'basico' THEN 15000
                    WHEN 'pro' THEN 20000
                    WHEN 'escala' THEN 23000
                END AS delta,
                CASE p.slug
                    WHEN 'basico' THEN 20000
                    WHEN 'pro' THEN 32000
                    WHEN 'escala' THEN 45000
                END AS new_limit
            FROM tenants t
            JOIN subscriptions s ON s.tenant_id = t.id
            JOIN plans p ON p.id = s.plan_id
            WHERE p.slug IN ('basico', 'pro', 'escala')
              AND NOT EXISTS (
                SELECT 1
                FROM credit_transactions c
                WHERE c.tenant_id = t.id
                  AND c.description LIKE 'Ajuste de cupo: el plan pasa a%'
              )
        ),
        applied AS (
            SELECT
                tenant_id,
                plan_credits,
                topup_credits,
                new_limit,
                LEAST(new_limit, plan_credits + delta) AS new_credits
            FROM bumps
            WHERE plan_credits < new_limit
              AND LEAST(new_limit, plan_credits + delta) > plan_credits
        )
        INSERT INTO credit_transactions (id, tenant_id, type, amount, balance_after, description, created_at)
        SELECT
            gen_random_uuid(),
            tenant_id,
            'manual_adjustment',
            new_credits - plan_credits,
            new_credits + topup_credits,
            'Ajuste de cupo: el plan pasa a ' || new_limit || ' respuestas',
            NOW()
        FROM applied
        """
    )
    op.execute(
        """
        UPDATE tenants t
        SET plan_credits = c.balance_after - COALESCE(t.topup_credits, 0),
            alert_80_sent = false,
            alert_0_sent = false,
            plan_status = CASE
                WHEN t.plan_status = 'paused'
                     AND (c.balance_after - COALESCE(t.topup_credits, 0)) > 0
                THEN 'active'
                ELSE t.plan_status
            END
        FROM credit_transactions c
        WHERE c.id = (
            SELECT c2.id
            FROM credit_transactions c2
            WHERE c2.tenant_id = t.id
              AND c2.description LIKE 'Ajuste de cupo: el plan pasa a%'
            ORDER BY c2.created_at DESC
            LIMIT 1
        )
          AND t.plan_credits < c.balance_after - COALESCE(t.topup_credits, 0)
        """
    )


def downgrade() -> None:
    # El saldo anterior no se reconstruye: el ajuste queda en credit_transactions.
    op.execute(
        """
        UPDATE plans
        SET features = COALESCE(features, '{}'::jsonb)
            || jsonb_build_object(
                'ai_monthly_replies', CASE slug
                    WHEN 'basico' THEN 5000
                    WHEN 'pro' THEN 12000
                    WHEN 'escala' THEN 22000
                END,
                'ai_daily_replies', 400
            )
        WHERE slug IN ('basico', 'pro', 'escala')
        """
    )
