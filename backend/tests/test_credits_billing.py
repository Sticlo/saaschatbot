"""Tests del sistema de suscripciones por ciclo, créditos prepago, Modo Legado (shadow) y webhooks Wompi."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.application.ai import ai_service
from app.application.billing import credit_service
from app.application.billing.credit_service import (
    MONTHLY_PLAN_CREDITS,
    MULTIMODAL_CREDIT_COST,
    TEXT_CREDIT_COST,
    can_process_ai,
    deduct_credits,
    sweep_credit_cycles,
)
from app.config import settings
from app.domain.entities import Conversation, CreditTransaction, Message, PaymentOrder, Tenant
from app.domain.entities.enums import (
    BillingCycle,
    ConversationMode,
    CreditTransactionType,
    MessageDirection,
    MessageSource,
    PlanStatus,
)
from tests.conftest import DATABASE_URL, make_wa_tenant, requires_db


def _new_db():
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    return engine, Session()


def _signed_wompi_event(
    *,
    tx_id: str,
    reference: str,
    amount_in_cents: int,
    status: str = "APPROVED",
    secret: str = "evt_secret_test",
    timestamp: int = 1733184000,
) -> tuple[dict, str]:
    payload = f"{tx_id}{status}{amount_in_cents}{timestamp}{secret}"
    checksum = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    event = {
        "event": "transaction.updated",
        "timestamp": timestamp,
        "data": {
            "transaction": {
                "id": tx_id,
                "reference": reference,
                "status": status,
                "amount_in_cents": amount_in_cents,
                "currency": "COP",
            }
        },
        "signature": {
            "properties": ["transaction.id", "transaction.status", "transaction.amount_in_cents"],
            "checksum": checksum,
        },
    }
    return event, checksum


def _register(client, tag: str) -> tuple[dict, dict]:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"CredBiz {tag}",
            "owner_name": "Dueña",
            "email": f"cred-{tag}@test.com",
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert reg.status_code == 201, reg.text
    body = reg.json()
    return body, {"Authorization": f"Bearer {body['access_token']}"}


@requires_db
def test_shadow_mode_never_blocks_or_alerts_but_records_usage(monkeypatch):
    """Modo Legado (`enforce_credits=False`): jamás bloquea ni manda alertas, pero registra consumo real."""
    alerts: list[dict] = []
    monkeypatch.setattr(credit_service, "_notify_credit_alert", lambda _db, **kw: alerts.append(kw))

    engine, db = _new_db()
    try:
        tenant = Tenant(
            business_name="Legacy Co",
            slug=f"legacy-{uuid.uuid4().hex[:8]}",
            plan_status=PlanStatus.PAST_DUE.value,
            plan_credits=0,
            topup_credits=0,
            enforce_credits=False,
        )
        db.add(tenant)
        db.commit()

        check = can_process_ai(db, tenant)
        assert check.allowed is True
        assert check.shadow_mode is True

        res = deduct_credits(
            db,
            tenant_id=tenant.id,
            amount=MULTIMODAL_CREDIT_COST,
            description="Audio/Imagen Gemini",
        )
        assert res.shadow_mode is True
        assert res.alert_80_triggered is False
        assert res.alert_0_triggered is False
        assert alerts == []

        tx = (
            db.query(CreditTransaction)
            .filter(CreditTransaction.tenant_id == tenant.id)
            .order_by(CreditTransaction.created_at.desc())
            .first()
        )
        assert tx is not None
        assert tx.type == CreditTransactionType.AI_USAGE.value
        assert tx.amount == -2
        assert tx.description == "Audio/Imagen Gemini"
    finally:
        db.close()
        engine.dispose()


@requires_db
def test_deduction_priority_and_alerts_80_and_0(monkeypatch):
    """Descuenta primero `plan_credits`, luego `topup_credits`; dispara alerta 80% y 0% una sola vez."""
    alerts: list[dict] = []
    monkeypatch.setattr(credit_service, "_notify_credit_alert", lambda _db, **kw: alerts.append(kw))

    engine, db = _new_db()
    try:
        tenant = Tenant(
            business_name="Controlled Co",
            slug=f"ctrl-{uuid.uuid4().hex[:8]}",
            plan_status=PlanStatus.ACTIVE.value,
            plan_credits=4001,
            topup_credits=2,
            enforce_credits=True,
        )
        db.add(tenant)
        db.commit()

        # Baja a 4.000 plan + 2 topup = 4.002 (> 4.000 -> sin alerta todavía)
        r1 = deduct_credits(db, tenant_id=tenant.id, amount=1, description="Respuesta texto DeepSeek")
        assert r1.plan_credits == 4000 and r1.topup_credits == 2
        assert r1.alert_80_triggered is False

        # Baja a 3.998 plan + 2 topup = 4.000 (<= 4.000 -> alerta 80% una vez)
        r2 = deduct_credits(db, tenant_id=tenant.id, amount=2, description="Audio/Imagen Gemini")
        assert r2.plan_credits == 3998 and r2.topup_credits == 2
        assert r2.alert_80_triggered is True
        assert [a["kind"] for a in alerts] == ["80"]

        # Siguiente consumo no duplica alerta 80%
        r3 = deduct_credits(db, tenant_id=tenant.id, amount=1, description="Respuesta texto DeepSeek")
        assert r3.alert_80_triggered is False
        assert len(alerts) == 1

        # Agotamos los 3.997 del plan + 1 de topup (prioridad plan -> topup)
        r4 = deduct_credits(db, tenant_id=tenant.id, amount=3998, description="Lote prueba")
        assert r4.plan_credits == 0
        assert r4.topup_credits == 1
        assert r4.alert_0_triggered is False

        # Último crédito de topup -> llega a 0, pausa segura y alerta 0%
        r5 = deduct_credits(db, tenant_id=tenant.id, amount=1, description="Respuesta texto DeepSeek")
        assert r5.plan_credits == 0 and r5.topup_credits == 0
        assert r5.alert_0_triggered is True
        assert [a["kind"] for a in alerts] == ["80", "0"]

        db.refresh(tenant)
        assert tenant.plan_status == PlanStatus.PAUSED.value
        assert can_process_ai(db, tenant).allowed is False
    finally:
        db.close()
        engine.dispose()


@requires_db
def test_zero_credits_blocks_gemini_and_deepseek_and_marks_manual(monkeypatch):
    """Con saldo 0 y `enforce_credits=True`, NO invoca Gemini ni DeepSeek y pasa el chat a atención humana."""
    called = {"gemini": 0, "deepseek": 0}
    monkeypatch.setattr(
        ai_service,
        "ensure_transcript",
        lambda *a, **kw: called.__setitem__("gemini", called["gemini"] + 1) or "hola",
    )
    monkeypatch.setattr(
        ai_service,
        "generate_qualify_reply",
        lambda *a, **kw: called.__setitem__("deepseek", called["deepseek"] + 1),
    )
    monkeypatch.setattr(
        ai_service,
        "generate_reply",
        lambda *a, **kw: called.__setitem__("deepseek", called["deepseek"] + 1),
    )
    monkeypatch.setattr(ai_service, "can_transcribe", lambda _m: True)

    engine, db = _new_db()
    try:
        tenant_detached, session = make_wa_tenant(db, label="ZeroCred")
        tenant = db.get(Tenant, tenant_detached.id)
        tenant.enforce_credits = True
        tenant.plan_status = PlanStatus.ACTIVE.value
        tenant.plan_credits = 0
        tenant.topup_credits = 0
        tenant.ai_global_enabled = True

        conv = Conversation(
            tenant_id=tenant.id,
            contact_phone="+573001234567",
            contact_name="Lead Real",
            mode=ConversationMode.AUTO.value,
            ai_active=True,
            unread_count=0,
            whatsapp_connection_id=session.active_connection_id,
        )
        db.add(conv)
        db.flush()
        msg = Message(
            tenant_id=tenant.id,
            conversation_id=conv.id,
            direction=MessageDirection.IN.value,
            source=MessageSource.CONTACT.value,
            body="[audio]",
            status="received",
        )
        db.add(msg)
        db.commit()

        ai_service.process_ai_reply(
            db,
            tenant_id=tenant.id,
            conversation_id=conv.id,
            message_id=msg.id,
        )
        db.commit()

        assert called["gemini"] == 0
        assert called["deepseek"] == 0
        db.refresh(conv)
        assert conv.mode == ConversationMode.MANUAL.value
        assert conv.unread_count >= 1
    finally:
        db.close()
        engine.dispose()


@requires_db
def test_wompi_webhook_topup_and_subscription_cycles(client, monkeypatch):
    """Webhook `/api/webhooks/wompi`: valida SHA256, acredita recarga, reactiva IA y procesa ciclos."""
    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    monkeypatch.setattr(settings, "wompi_public_key", "pub_test_credits")
    monkeypatch.setattr(settings, "wompi_private_key", "")
    monkeypatch.setattr(settings, "wompi_integrity_secret", "int_secret_credits")
    monkeypatch.setattr(settings, "wompi_events_secret", "evt_secret_test")

    tag = uuid.uuid4().hex[:8]
    _, headers = _register(client, tag)

    blocked = client.post("/api/v1/billing/orders", headers=headers, json={"concept": "topup_10k"})
    assert blocked.status_code == 400

    # Una recarga vieja, ya pagada, todavía puede acreditarse si la orden existe.
    engine, db = _new_db()
    try:
        me = client.get("/api/v1/auth/me", headers=headers).json()
        tenant = db.query(Tenant).filter(Tenant.id == me["tenant_id"]).one()
        tenant.plan_status = PlanStatus.PAUSED.value
        tenant.plan_credits = 0
        tenant.topup_credits = 0
        tenant.enforce_credits = True
        order = PaymentOrder(
            tenant_id=tenant.id,
            reference=f"ord-legacy-{tag}",
            concept="topup_10k",
            amount_cop=50_000,
            credits_to_add=10_000,
            status="pending",
            customer_email=f"cred-{tag}@test.com",
        )
        db.add(order)
        db.commit()
        ref = order.reference
        tenant_id = tenant.id
    finally:
        db.close()

    event, checksum = _signed_wompi_event(
        tx_id="tx-topup-1", reference=ref, amount_in_cents=5_000_000
    )
    bad = client.post("/api/webhooks/wompi", json=event, headers={"X-Event-Checksum": "deadbeef"})
    assert bad.status_code == 401

    tampered_event, tampered_cs = _signed_wompi_event(
        tx_id="tx-topup-bad", reference=ref, amount_in_cents=100_000
    )
    t_res = client.post("/api/webhooks/wompi", json=tampered_event, headers={"X-Event-Checksum": tampered_cs})
    assert t_res.status_code == 200
    credits_before = client.get("/api/v1/billing/credits", headers=headers).json()
    assert credits_before["topup_credits"] == 0

    ok = client.post("/api/webhooks/wompi", json=event, headers={"X-Event-Checksum": checksum})
    assert ok.status_code == 200

    ok2 = client.post("/api/webhooks/wompi", json=event, headers={"X-Event-Checksum": checksum})
    assert ok2.status_code == 200

    summary = client.get("/api/v1/billing/credits", headers=headers).json()
    assert summary["plan_status"] == PlanStatus.ACTIVE.value
    assert summary["topup_credits"] == 10_000
    assert summary["packages"] == []
    assert summary["plan_credits_limit"] == 20_000
    assert any(tx["type"] == "topup_purchase" and tx["amount"] == 10_000 for tx in summary["transactions"])

    sub_ord = client.post(
        "/api/v1/billing/orders",
        headers=headers,
        json={"concept": "subscription_annual", "plan_slug": "basico"},
    ).json()
    assert sub_ord["amount_cop"] == 3_000_000
    sub_evt, sub_cs = _signed_wompi_event(
        tx_id="tx-annual-1",
        reference=sub_ord["reference"],
        amount_in_cents=300_000_000,
    )
    assert client.post("/api/webhooks/wompi", json=sub_evt, headers={"X-Event-Checksum": sub_cs}).status_code == 200

    after_sub = client.get("/api/v1/billing/credits", headers=headers).json()
    assert after_sub["billing_cycle"] == BillingCycle.ANNUAL.value
    assert after_sub["plan_credits"] == 20_000
    assert after_sub["topup_credits"] == 10_000

    engine.dispose()


@requires_db
def test_cron_sweeper_monthly_reset_and_overdue_protection():
    """Cron diario: reinicia 20.000/mes en planes anuales vigentes y protege clientes en Modo Legado."""
    engine, db = _new_db()
    try:
        now = datetime.now(timezone.utc)

        # 1. Cliente anual vigente con fecha de reinicio vencida ayer -> debe reiniciar a 20.000 y conservar topup
        annual = Tenant(
            business_name="Annual Biz",
            slug=f"ann-{uuid.uuid4().hex[:8]}",
            plan_status=PlanStatus.PAUSED.value,
            billing_cycle=BillingCycle.ANNUAL.value,
            current_period_end=now + timedelta(days=200),
            credits_reset_at=now - timedelta(hours=2),
            plan_credits=0,
            topup_credits=7500,
            alert_80_sent=True,
            alert_0_sent=True,
            enforce_credits=True,
        )
        # 2. Cliente controlado cuyo periodo venció hace 10 días -> past_due
        overdue = Tenant(
            business_name="Overdue Biz",
            slug=f"ovd-{uuid.uuid4().hex[:8]}",
            plan_status=PlanStatus.ACTIVE.value,
            billing_cycle=BillingCycle.MONTHLY.value,
            current_period_end=now - timedelta(days=10),
            plan_credits=5000,
            enforce_credits=True,
        )
        # 3. Cliente legado cuyo periodo venció hace 10 días -> JAMÁS pasa a past_due
        legacy = Tenant(
            business_name="Legacy Safe Biz",
            slug=f"leg-{uuid.uuid4().hex[:8]}",
            plan_status=PlanStatus.ACTIVE.value,
            billing_cycle=BillingCycle.MONTHLY.value,
            current_period_end=now - timedelta(days=10),
            plan_credits=0,
            enforce_credits=False,
        )
        db.add_all([annual, overdue, legacy])
        db.commit()

        result = sweep_credit_cycles(db, now=now)
        assert result["monthly_resets"] >= 1
        assert result["past_due"] >= 1

        db.refresh(annual)
        db.refresh(overdue)
        db.refresh(legacy)

        assert annual.plan_credits == MONTHLY_PLAN_CREDITS
        assert annual.topup_credits == 7500
        assert annual.plan_status == PlanStatus.ACTIVE.value
        assert annual.alert_80_sent is False
        assert annual.credits_reset_at > now

        assert overdue.plan_status == PlanStatus.PAST_DUE.value
        assert legacy.plan_status == PlanStatus.ACTIVE.value
    finally:
        db.close()
        engine.dispose()


@requires_db
def test_superadmin_can_toggle_enforce_credits(client, monkeypatch):
    """Superadmin puede activar/desactivar `enforce_credits` desde la consola de plataforma."""
    tag = uuid.uuid4().hex[:8]
    admin_email = f"admin-{tag}@test.com"
    monkeypatch.setattr(settings, "platform_admin_emails", admin_email)

    reg = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"Admin {tag}",
            "owner_name": "Admin",
            "email": admin_email,
            "password": "password123",
            "accept_legal": True,
        },
    )
    admin_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    tenant_id = client.get("/api/v1/auth/me", headers=admin_headers).json()["tenant_id"]

    # Desactivar (pasar a Modo Legado)
    r1 = client.patch(
        f"/api/v1/platform/tenants/{tenant_id}",
        headers=admin_headers,
        json={"enforce_credits": False},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["tenant"]["credits"]["enforce_credits"] is False

    # Reactivar control de créditos
    r2 = client.patch(
        f"/api/v1/platform/tenants/{tenant_id}",
        headers=admin_headers,
        json={"enforce_credits": True, "adjust_topup_credits": 5000},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["tenant"]["credits"]["enforce_credits"] is True
    assert r2.json()["tenant"]["credits"]["topup_credits"] == 5000


@requires_db
def test_tenant_monthly_override_replaces_plan_quota():
    from types import SimpleNamespace

    from app.application.platform.tenant_overrides import normalize_overrides

    engine, db = _new_db()
    try:
        overrides = normalize_overrides({"limits": {"ai_monthly_replies": 24000}})
        assert overrides["limits"]["ai_monthly_replies"] == 24000
        tenant = Tenant(
            business_name="Hotel Override",
            slug=f"override-{uuid.uuid4().hex[:8]}",
            plan_status=PlanStatus.ACTIVE.value,
            plan_credits=19992,
            topup_credits=0,
            enforce_credits=True,
            platform_overrides=overrides,
        )
        other = Tenant(
            business_name="Other Legacy",
            slug=f"other-{uuid.uuid4().hex[:8]}",
            plan_status=PlanStatus.ACTIVE.value,
            plan_credits=20000,
            topup_credits=0,
            enforce_credits=True,
        )
        db.add_all([tenant, other])
        db.commit()

        legacy_plan = SimpleNamespace(features={"ai_monthly_replies": 20000})
        assert credit_service.tenant_reply_limit(db, tenant.id) == 24000
        assert credit_service.get_credit_summary(db, tenant)["plan_credits_limit"] == 24000

        credit_service.apply_paid_plan_quota(
            db,
            tenant=tenant,
            plan=legacy_plan,
            description="Renovación",
            legacy=True,
        )
        credit_service.apply_paid_plan_quota(
            db,
            tenant=other,
            plan=legacy_plan,
            description="Renovación",
            legacy=True,
        )
        db.commit()
        db.refresh(tenant)
        db.refresh(other)
        assert tenant.plan_credits == 24000
        assert other.plan_credits == 20000
    finally:
        db.close()
        engine.dispose()
