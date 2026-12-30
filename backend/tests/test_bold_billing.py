"""Bold: firma de integridad, webhook y cobro local sin tocar Wompi."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid

from app.application.billing.bold_service import (
    bold_integrity_signature,
    bold_voucher_matches,
    verify_bold_signature,
)
from app.config import settings
from tests.conftest import requires_db


def _register(client, tag: str) -> dict:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"BoldBiz {tag}",
            "owner_name": "Dueña",
            "email": f"bold-{tag}@test.com",
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert reg.status_code == 201, reg.text
    token = reg.json().get("access_token")
    return {"Authorization": f"Bearer {token}"}


def _sign(raw: bytes, secret: str) -> str:
    encoded = base64.b64encode(raw)
    return hmac.new(secret.encode("utf-8"), encoded, hashlib.sha256).hexdigest()


def test_bold_integrity_uses_pesos(monkeypatch):
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    expected = hashlib.sha256(b"ord-abc200000COPsecret-test").hexdigest()
    assert bold_integrity_signature("ord-abc", 200_000) == expected


def test_bold_voucher_match_requires_reference_and_amount():
    voucher = {"reference_id": "ord-abc", "total": 200_000, "payment_status": "APPROVED"}
    assert bold_voucher_matches(voucher, reference="ord-abc", amount_cop=200_000)
    assert not bold_voucher_matches(voucher, reference="ord-abc", amount_cop=250_000)
    assert not bold_voucher_matches(voucher, reference="other", amount_cop=200_000)


def test_bold_webhook_signature_sandbox_uses_empty_secret(monkeypatch):
    monkeypatch.setattr(settings, "bold_sandbox", True)
    monkeypatch.setattr(settings, "bold_secret_key", "should-not-be-used")
    raw = b'{"type":"SALE_APPROVED"}'
    assert verify_bold_signature(raw, _sign(raw, ""))
    assert not verify_bold_signature(raw, _sign(raw, "should-not-be-used"))


@requires_db
def test_billing_config_prefers_bold(client, monkeypatch):
    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    monkeypatch.setattr(settings, "bold_sandbox", True)
    monkeypatch.setattr(settings, "wompi_public_key", "pub_test_should_not_win")
    cfg = client.get("/api/v1/billing/config").json()
    assert cfg["provider"] == "bold"
    assert cfg["enabled"] is True
    assert cfg["public_key"] == "identity-test"
    assert cfg["auto_renew_enabled"] is False
    assert cfg["sandbox"] is True


@requires_db
def test_bold_order_charges_new_cycle_price(client, monkeypatch):
    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    monkeypatch.setattr(settings, "site_public_url", "http://127.0.0.1:4200")
    headers = _register(client, uuid.uuid4().hex[:8])
    res = client.post("/api/v1/billing/orders", headers=headers, json={"concept": "subscription_monthly"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["provider"] == "bold"
    assert body["amount_cop"] == 300_000
    assert body["public_key"] == "identity-test"
    assert body["redirect_url"].startswith("http://localhost:4200/mi-plan?")
    expected = bold_integrity_signature(body["reference"], 300_000)
    assert body["integrity_signature"] == expected


@requires_db
def test_bold_checkout_keeps_current_plan_price(client, monkeypatch):
    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    headers = _register(client, uuid.uuid4().hex[:8])
    res = client.post("/api/v1/billing/checkout", headers=headers, json={"plan_slug": "basico"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["provider"] == "bold"
    assert body["amount_cop"] == 300_000
    assert body["plan_slug"] == "basico"
    pro = client.post("/api/v1/billing/checkout", headers=headers, json={"plan_slug": "pro"})
    assert pro.status_code == 200, pro.text
    assert pro.json()["amount_cop"] == 369_000
    topup = client.post("/api/v1/billing/orders", headers=headers, json={"concept": "topup_10k"})
    assert topup.status_code == 400
    assert body["redirect_url"].startswith("http://localhost:4200/mi-plan?")


def test_only_the_test_email_pays_the_special_amount(monkeypatch):
    from app.application.billing.bold_service import charge_amount_cop

    monkeypatch.setattr(settings, "bold_test_payer_email", "kofix459@gmail.com")
    monkeypatch.setattr(settings, "bold_test_amount_cop", 1000)
    assert charge_amount_cop("kofix459@gmail.com", 200_000) == 1000
    assert charge_amount_cop("otro@test.com", 250_000) == 250_000


@requires_db
def test_legacy_clients_keep_the_previous_plan_price(client, monkeypatch):
    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    monkeypatch.setattr(settings, "bold_test_amount_cop", 0)
    email = f"legacy-{uuid.uuid4().hex[:8]}@test.com"
    monkeypatch.setattr(settings, "legacy_plan_price_emails", email)
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": "Cliente actual",
            "owner_name": "Dueña",
            "email": email,
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert reg.status_code == 201, reg.text
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    from app.application.billing.plan_service import get_plan_by_slug
    from app.domain.entities import Subscription, Tenant, User
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).one()
        legacy = get_plan_by_slug(db, "fundador")
        assert legacy is not None
        sub = db.query(Subscription).filter(Subscription.tenant_id == tenant.id).one()
        sub.plan_id = legacy.id
        tenant.enforce_credits = False
        db.commit()

    summary = client.get("/api/v1/subscriptions/me", headers=headers).json()
    assert summary["plan"]["slug"] == "fundador"
    assert summary["plan"]["price_cop"] == 200_000
    order = client.post("/api/v1/billing/orders", headers=headers, json={"concept": "subscription_monthly"})
    assert order.status_code == 200, order.text
    assert order.json()["amount_cop"] == 200_000
    checkout = client.post("/api/v1/billing/checkout", headers=headers, json={"plan_slug": "fundador"})
    assert checkout.status_code == 200, checkout.text
    assert checkout.json()["amount_cop"] == 200_000
    basico = client.post(
        "/api/v1/billing/orders",
        headers=headers,
        json={"concept": "subscription_monthly", "plan_slug": "basico"},
    )
    assert basico.status_code == 200, basico.text
    assert basico.json()["amount_cop"] == 200_000
    assert basico.json()["credits_to_add"] == 20000
    public = client.post("/api/v1/billing/orders", headers=headers, json={"concept": "subscription_monthly", "plan_slug": "pro"})
    assert public.status_code == 200, public.text
    assert public.json()["amount_cop"] == 369_000


@requires_db
def test_active_plan_can_be_renewed_days_before_it_ends(client, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app.application.billing import checkout_service
    from app.application.billing.plan_service import get_plan_by_slug
    from app.domain.entities import Subscription, Tenant, User
    from app.infrastructure.persistence.database import SessionLocal

    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    monkeypatch.setattr(settings, "bold_test_amount_cop", 0)
    email = f"early-{uuid.uuid4().hex[:8]}@test.com"
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": "Renueva antes",
            "owner_name": "Dueña",
            "email": email,
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert reg.status_code == 201, reg.text
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    end = datetime.now(timezone.utc) + timedelta(days=20)
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).one()
        plan = get_plan_by_slug(db, "basico")
        sub = db.query(Subscription).filter(Subscription.tenant_id == tenant.id).one()
        sub.plan_id = plan.id
        sub.status = "active"
        sub.current_period_start = end - timedelta(days=30)
        sub.current_period_end = end
        db.commit()

    session = client.post("/api/v1/billing/checkout", headers=headers, json={"plan_slug": "basico"})
    assert session.status_code == 200, session.text
    body = session.json()
    paid = {
        "reference_id": body["reference"],
        "total": body["amount_cop"],
        "payment_status": "APPROVED",
        "transaction_id": "tx-early",
    }
    monkeypatch.setattr(checkout_service, "fetch_bold_voucher", lambda _ref: paid)
    status = client.get(f"/api/v1/billing/checkout/{body['reference']}", headers=headers).json()
    assert status["status"] == "approved"

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        sub = db.query(Subscription).filter(Subscription.tenant_id == user.tenant_id).one()
        renewed_end = sub.current_period_end
        if renewed_end.tzinfo is None:
            renewed_end = renewed_end.replace(tzinfo=timezone.utc)
        assert abs((renewed_end - (end + timedelta(days=30))).total_seconds()) < 5


@requires_db
def test_bold_webhook_ignores_unknown_reference(client, monkeypatch):
    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    monkeypatch.setattr(settings, "bold_sandbox", True)
    raw = json.dumps(
        {"type": "SALE_APPROVED", "data": {"metadata": {"reference": "PAPELERIA-1"}}}
    ).encode("utf-8")
    res = client.post(
        "/api/v1/billing/bold/webhook",
        content=raw,
        headers={"X-Bold-Signature": _sign(raw, ""), "Content-Type": "application/json"},
    )
    assert res.status_code == 200, res.text


@requires_db
def test_paid_checkout_reactivates_past_due_plan(client, monkeypatch):
    from app.application.billing import checkout_service
    from app.domain.entities import PlanStatus, Tenant, User
    from app.infrastructure.persistence.database import SessionLocal

    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    email = f"bold-{uuid.uuid4().hex[:8]}@test.com"
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": "Bold Reactiva",
            "owner_name": "Dueña",
            "email": email,
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert reg.status_code == 201, reg.text
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).one()
        tenant.plan_status = PlanStatus.PAST_DUE.value
        db.commit()

    session = client.post("/api/v1/billing/checkout", headers=headers, json={"plan_slug": "pro"}).json()
    paid = {
        "reference_id": session["reference"],
        "total": session["amount_cop"],
        "payment_status": "APPROVED",
        "transaction_id": "tx-reactiva",
    }
    monkeypatch.setattr(checkout_service, "fetch_bold_voucher", lambda _ref: paid)
    status = client.get(f"/api/v1/billing/checkout/{session['reference']}", headers=headers).json()
    assert status["status"] == "approved"
    assert status["plan_slug"] == "pro"

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).one()
        assert tenant.plan_status == PlanStatus.ACTIVE.value


@requires_db
def test_reconcile_activates_paid_bold_checkout(client, monkeypatch):
    from app.application.billing import checkout_service
    from app.domain.entities import PlanStatus, Tenant, User
    from app.infrastructure.persistence.database import SessionLocal

    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    email = f"bold-{uuid.uuid4().hex[:8]}@test.com"
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": "Bold Concilia",
            "owner_name": "Dueña",
            "email": email,
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert reg.status_code == 201, reg.text
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).one()
        tenant.plan_status = PlanStatus.PAST_DUE.value
        db.commit()

    session = client.post("/api/v1/billing/checkout", headers=headers, json={"plan_slug": "pro"}).json()
    paid = {
        "reference_id": session["reference"],
        "total": session["amount_cop"],
        "payment_status": "APPROVED",
        "transaction_id": "tx-concilia",
    }
    monkeypatch.setattr(checkout_service, "fetch_bold_voucher", lambda _ref: paid)
    body = client.post("/api/v1/billing/reconcile", headers=headers).json()
    assert body["activated"] is True
    assert body["checkout"]["status"] == "approved"
    sub = client.get("/api/v1/subscriptions/me", headers=headers).json()
    assert sub["is_paid"] is True


@requires_db
def test_bold_webhook_rejects_bad_signature(client, monkeypatch):
    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    monkeypatch.setattr(settings, "bold_sandbox", True)
    raw = b'{"type":"SALE_APPROVED","data":{"metadata":{"reference":"ord-x"}}}'
    res = client.post(
        "/api/v1/billing/bold/webhook",
        content=raw,
        headers={"X-Bold-Signature": "deadbeef", "Content-Type": "application/json"},
    )
    assert res.status_code == 401
