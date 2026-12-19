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
    assert [p["slug"] for p in plans] == ["pro", "pro-unrestricted", "blindado"]
    assert [p["name"] for p in plans] == ["Normal", "Pro sin restricciones", "Blindado"]
    assert [p["price_cop"] for p in plans] == [200_000, 800_000, 2_600_000]
    assert plans[0]["features"]["setup_fee_cop"] == 0
    assert plans[1]["features"]["setup_fee_cop"] == 400_000
    assert plans[1]["features"]["setup_fee_optional"] is True
    assert plans[1]["features"]["uncensored_ai"] is True
    assert plans[0]["features"]["official_whatsapp_api"] is True
    assert plans[0]["price_cop"] == 200_000
    assert plans[2]["features"]["official_whatsapp_api"] is True
    assert plans[2]["features"]["message_costs_above_daily_chats"] == 1000
    assert plans[0]["trial_bait_limit"] == 10
    assert plans[0]["daily_bait_limit"] == 100
    assert plans[0]["max_team_members"] == 5
    assert plans[0]["features"]["ai_daily_replies"] == 0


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
    assert body["plan"]["slug"] == "pro"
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
