from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from tests.conftest import requires_db

pytestmark = requires_db
def _register(client: TestClient, suffix=None) -> dict:
    tag = suffix or uuid.uuid4().hex[:8]
    payload = {
        "business_name": f"Negocio Test {tag}",
        "owner_name": "Owner Test",
        "email": f"owner-{tag}@test.com",
        "password": "password123",
        "accept_legal": True,
    }
    response = client.post("/api/v1/auth/register", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_list_public_plans(client: TestClient):
    response = client.get("/api/v1/plans")
    assert response.status_code == 200
    plans = response.json()
    assert [p["slug"] for p in plans] == ["basico", "pro", "escala"]
    assert [p["name"] for p in plans] == ["Básico", "Pro", "Escala"]
    assert [p["price_cop"] for p in plans] == [300_000, 369_000, 459_000]
    assert [p["features"]["ai_monthly_replies"] for p in plans] == [20_000, 32_000, 45_000]
    assert plans[0]["features"]["setup_fee_cop"] == 0
    assert plans[0]["features"]["official_whatsapp_api"] is True
    assert plans[0]["trial_bait_limit"] == 10
    assert plans[0]["daily_bait_limit"] == 100
    assert [p["max_team_members"] for p in plans] == [2, 5, 10]
    assert [p["features"]["ai_daily_replies"] for p in plans] == [1_600, 2_600, 3_600]
    assert [p["features"]["google_calendar"] for p in plans] == [False, True, True]
    assert [p["features"]["site_connection"] for p in plans] == [False, True, True]
    assert [p["features"]["quotes"] for p in plans] == [False, True, True]


def test_only_legacy_emails_stay_on_the_current_plan(client: TestClient, monkeypatch):
    from app.application.billing.plan_service import ensure_public_plans
    from app.config import settings
    from app.domain.entities import Plan, Subscription, Tenant, User
    from app.infrastructure.persistence.database import SessionLocal

    email = f"legacy-keep-{uuid.uuid4().hex[:8]}@test.com"
    other = f"nuevo-{uuid.uuid4().hex[:8]}@test.com"
    monkeypatch.setattr(settings, "legacy_plan_price_emails", email)
    for business, owner_email in (("Cliente actual", email), ("Cliente nuevo", other)):
        response = client.post(
            "/api/v1/auth/register",
            json={
                "business_name": business,
                "owner_name": "Dueña",
                "email": owner_email,
                "password": "password123",
                "accept_legal": True,
            },
        )
        assert response.status_code == 201, response.text

    with SessionLocal() as db:
        legacy = db.query(Plan).filter(Plan.slug == "fundador").one()
        for owner_email in (email, other):
            user = db.query(User).filter(User.email == owner_email).one()
            sub = db.query(Subscription).filter(Subscription.tenant_id == user.tenant_id).one()
            sub.plan_id = legacy.id
            tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).one()
            tenant.enforce_credits = True
        db.commit()
        ensure_public_plans(db)
        kept = db.query(User).filter(User.email == email).one()
        moved = db.query(User).filter(User.email == other).one()
        kept_sub = db.query(Subscription).filter(Subscription.tenant_id == kept.tenant_id).one()
        moved_sub = db.query(Subscription).filter(Subscription.tenant_id == moved.tenant_id).one()
        kept_plan = db.query(Plan).filter(Plan.id == kept_sub.plan_id).one()
        moved_plan = db.query(Plan).filter(Plan.id == moved_sub.plan_id).one()
        kept_tenant = db.query(Tenant).filter(Tenant.id == kept.tenant_id).one()
        assert kept_plan.slug == "fundador"
        assert kept_tenant.enforce_credits is True
        assert moved_plan.slug == "basico"
        moved_tenant = db.query(Tenant).filter(Tenant.id == moved.tenant_id).one()
        assert moved_tenant.enforce_credits is True


def test_register_login_and_subscription(client: TestClient):
    auth = _register(client)
    headers = {"Authorization": f"Bearer {auth['access_token']}"}

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["role"] == "owner"

    sub = client.get("/api/v1/subscriptions/me", headers=headers)
    assert sub.status_code == 200
    body = sub.json()
    assert body["is_trial"] is True
    assert body["trial_bait_remaining"] == 10
    assert body["plan"]["slug"] == "basico"
    assert body["plan"]["price_cop"] == 300_000
    assert body["needs_payment"] is False


def test_lookup_email(client: TestClient):
    auth = _register(client)
    email = auth["email"]

    existing = client.post("/api/v1/auth/lookup-email", json={"email": email})
    assert existing.status_code == 200
    assert existing.json()["exists"] is True
    assert existing.json()["email"] == email

    missing = client.post(
        "/api/v1/auth/lookup-email",
        json={"email": f"missing-{uuid.uuid4().hex[:8]}@test.com"},
    )
    assert missing.status_code == 200
    assert missing.json()["exists"] is False


    assert missing.json()["exists"] is False


def test_auth_providers(client: TestClient):
    response = client.get("/api/v1/auth/providers")
    assert response.status_code == 200
    body = response.json()
    assert "google" in body
    assert "github" in body


def test_change_password(client: TestClient):
    auth = _register(client)
    headers = {"Authorization": f"Bearer {auth['access_token']}"}
    email = auth["email"]

    bad = client.patch(
        "/api/v1/auth/me/password",
        headers=headers,
        json={"current_password": "wrong", "new_password": "newpassword123"},
    )
    assert bad.status_code == 400

    ok = client.patch(
        "/api/v1/auth/me/password",
        headers=headers,
        json={"current_password": "password123", "new_password": "newpassword123"},
    )
    assert ok.status_code == 204

    login_old = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "password123"},
    )
    assert login_old.status_code == 401

    login_new = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "newpassword123"},
    )
    assert login_new.status_code == 200


def test_audit_logs_owner_only(client: TestClient):
    auth = _register(client)
    headers = {"Authorization": f"Bearer {auth['access_token']}"}

    logs = client.get("/api/v1/audit-logs", headers=headers)
    assert logs.status_code == 200
    actions = [row["action"] for row in logs.json()]
    assert "tenant.registered" in actions
