from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from tests.conftest import requires_db

pytestmark = requires_db


def _register(client: TestClient) -> dict:
    tag = uuid.uuid4().hex[:8]
    email = f"citas-{tag}@test.com"
    response = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"Citas {tag}",
            "owner_name": "Dueña",
            "email": email,
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return {"headers": {"Authorization": f"Bearer {body['access_token']}"}, "email": email}


def _pay(email: str, slug: str) -> None:
    from app.application.billing.plan_service import get_plan_by_slug
    from app.domain.entities import Subscription, User
    from app.infrastructure.persistence.database import SessionLocal

    end = datetime.now(timezone.utc) + timedelta(days=20)
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        plan = get_plan_by_slug(db, slug)
        sub = db.query(Subscription).filter(Subscription.tenant_id == user.tenant_id).one()
        sub.plan_id = plan.id
        sub.status = "active"
        sub.trial_ends_at = None
        sub.current_period_start = end - timedelta(days=30)
        sub.current_period_end = end
        db.commit()


def test_basico_keeps_citas_and_blocks_google(client: TestClient):
    account = _register(client)
    _pay(account["email"], "basico")
    schedule = client.get("/api/v1/appointments/schedule", headers=account["headers"])
    assert schedule.status_code == 200, schedule.text
    assert schedule.json()["ai_booking_allowed"] is True
    calendar = client.get("/api/v1/appointments/calendar", headers=account["headers"])
    assert calendar.status_code == 200, calendar.text
    assert calendar.json()["allowed"] is False
    connect = client.post("/api/v1/appointments/calendar/connect", headers=account["headers"])
    assert connect.status_code == 403
    assert connect.json()["detail"] == "Conectar Google va en el plan Pro."
    summary = client.get("/api/v1/subscriptions/me", headers=account["headers"]).json()
    assert summary["google_calendar_allowed"] is False
    assert summary["plan"]["features"]["google_calendar"] is False


def test_pro_can_connect_google(client: TestClient):
    account = _register(client)
    _pay(account["email"], "pro")
    calendar = client.get("/api/v1/appointments/calendar", headers=account["headers"])
    assert calendar.status_code == 200, calendar.text
    assert calendar.json()["allowed"] is True
    summary = client.get("/api/v1/subscriptions/me", headers=account["headers"]).json()
    assert summary["google_calendar_allowed"] is True
