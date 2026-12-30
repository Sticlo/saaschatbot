"""Fundador es invisible: funciones de Escala, 20.000 respuestas y solo para quien elijas."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.config import settings
from tests.conftest import requires_db

pytestmark = requires_db


def _register(client: TestClient) -> dict:
    tag = uuid.uuid4().hex[:8]
    email = f"fundador-{tag}@test.com"
    response = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"Fundador {tag}",
            "owner_name": "Dueña",
            "email": email,
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return {"headers": {"Authorization": f"Bearer {body['access_token']}"}, "email": email}


def _put_on_founder(email: str, *, assigned: bool) -> None:
    from app.application.billing.plan_service import get_plan_by_slug
    from app.application.billing.tenant_service import log_audit
    from app.domain.entities import Subscription, User
    from app.infrastructure.persistence.database import SessionLocal

    end = datetime.now(timezone.utc) + timedelta(days=20)
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        plan = get_plan_by_slug(db, "fundador")
        assert plan is not None
        sub = db.query(Subscription).filter(Subscription.tenant_id == user.tenant_id).one()
        previous = sub.plan.name if sub.plan else None
        sub.plan_id = plan.id
        sub.status = "active"
        sub.trial_ends_at = None
        sub.current_period_start = end - timedelta(days=30)
        sub.current_period_end = end
        if assigned:
            log_audit(
                db,
                tenant_id=user.tenant_id,
                user_id=None,
                action="platform.plan_changed",
                details={"from": previous, "to": "Fundador"},
                message="Plan cambiado a Fundador",
            )
        db.commit()


def test_public_catalog_hides_founder_plan(client: TestClient):
    plans = client.get("/api/v1/plans").json()
    slugs = [plan["slug"] for plan in plans]
    assert slugs == ["basico", "pro", "escala"]
    assert "fundador" not in slugs
    assert "actual" not in slugs


def test_founder_plan_has_escala_tools_and_basico_quota(client: TestClient):
    account = _register(client)
    _put_on_founder(account["email"], assigned=True)
    summary = client.get("/api/v1/subscriptions/me", headers=account["headers"]).json()
    plan = summary["plan"]
    assert plan["slug"] == "fundador"
    assert plan["name"] == "Fundador"
    assert plan["price_cop"] == 200_000
    assert plan["max_team_members"] == 10
    assert plan["features"]["ai_monthly_replies"] == 20_000
    assert plan["features"]["ai_daily_replies"] == 0
    assert summary["google_calendar_allowed"] is True
    assert summary["site_connection_allowed"] is True
    assert summary["quotes_allowed"] is True
    assert summary["shopify_allowed"] is True
    assert summary["siigo_allowed"] is True


def test_chosen_client_stays_on_founder_and_can_renew(client: TestClient, monkeypatch):
    from app.application.billing.plan_service import ensure_public_plans
    from app.domain.entities import Plan, Subscription, User
    from app.infrastructure.persistence.database import SessionLocal

    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    monkeypatch.setattr(settings, "bold_test_amount_cop", 0)
    account = _register(client)
    _put_on_founder(account["email"], assigned=True)

    with SessionLocal() as db:
        ensure_public_plans(db)
        user = db.query(User).filter(User.email == account["email"]).one()
        sub = db.query(Subscription).filter(Subscription.tenant_id == user.tenant_id).one()
        plan = db.query(Plan).filter(Plan.id == sub.plan_id).one()
        assert plan.slug == "fundador"

    order = client.post(
        "/api/v1/billing/orders",
        headers=account["headers"],
        json={"concept": "subscription_monthly", "plan_slug": "fundador"},
    )
    assert order.status_code == 200, order.text
    assert order.json()["amount_cop"] == 200_000
    assert order.json()["credits_to_add"] == 20_000
    checkout = client.post(
        "/api/v1/billing/checkout",
        headers=account["headers"],
        json={"plan_slug": "fundador"},
    )
    assert checkout.status_code == 200, checkout.text
    assert checkout.json()["amount_cop"] == 200_000


def test_outsider_cannot_buy_founder_plan(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "bold_identity_key", "identity-test")
    monkeypatch.setattr(settings, "bold_secret_key", "secret-test")
    account = _register(client)
    order = client.post(
        "/api/v1/billing/orders",
        headers=account["headers"],
        json={"concept": "subscription_monthly", "plan_slug": "fundador"},
    )
    assert order.status_code == 400
    checkout = client.post(
        "/api/v1/billing/checkout",
        headers=account["headers"],
        json={"plan_slug": "fundador"},
    )
    assert checkout.status_code == 400


def test_unassigned_client_is_moved_off_founder(client: TestClient):
    from app.application.billing.plan_service import ensure_public_plans
    from app.domain.entities import Plan, Subscription, User
    from app.infrastructure.persistence.database import SessionLocal

    account = _register(client)
    _put_on_founder(account["email"], assigned=False)
    with SessionLocal() as db:
        ensure_public_plans(db)
        user = db.query(User).filter(User.email == account["email"]).one()
        sub = db.query(Subscription).filter(Subscription.tenant_id == user.tenant_id).one()
        plan = db.query(Plan).filter(Plan.id == sub.plan_id).one()
        assert plan.slug == "basico"
