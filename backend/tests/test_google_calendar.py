"""El calendario de Google recibe la cita y, si toca, le pone el enlace de Meet."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.application.appointments import google_calendar_service as calendar
from tests.conftest import requires_db
from tests.test_appointment_agenda import _owner_headers, _tomorrow


class _Response:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


def test_calendar_state_is_single_use(monkeypatch):
    monkeypatch.setattr(calendar, "calendar_available", lambda: True)
    monkeypatch.setattr(calendar.settings, "google_client_id", "cliente-de-prueba")
    url = calendar.start_calendar_connect(tenant_id=uuid.uuid4(), user_id=uuid.uuid4())
    assert "calendar.app.created" in url
    assert "calendar.events" not in url
    assert "access_type=offline" in url
    state = url.split("state=")[1].split("&")[0]
    assert calendar.pop_calendar_state(state) is not None
    assert calendar.pop_calendar_state(state) is None
    assert calendar.pop_calendar_state("login-state") is None


def test_meet_link_comes_from_the_event():
    assert calendar._meet_link({"hangoutLink": "https://meet.google.com/abc-defg-hij"}) == "https://meet.google.com/abc-defg-hij"
    assert calendar._meet_link({"conferenceData": {"entryPoints": [{"entryPointType": "video", "uri": "https://meet.google.com/xyz"}]}}) == "https://meet.google.com/xyz"
    assert calendar._meet_link({}) == ""


@requires_db
def test_connected_calendar_creates_the_meet_and_updates_the_event(client: TestClient, monkeypatch):
    headers = _owner_headers(client)
    base = "/api/v1/appointments"
    day = _tomorrow()
    calls: list[tuple] = []

    def fake_request(method, url, token, *, json=None, params=None):
        calls.append((method, url, json))
        if method == "DELETE":
            return _Response(204)
        if url.rstrip("/").endswith("/calendars") and method == "POST":
            return _Response(200, {"id": "citas-omitel"})
        if "/calendars/" in url and "/events" not in url:
            return _Response(200, {"id": "citas-omitel"})
        event_id = (json or {}).get("id") or url.rstrip("/").split("/")[-1]
        payload = {"id": event_id, "hangoutLink": "https://meet.google.com/blade-meet"}
        return _Response(200, payload)

    monkeypatch.setattr(calendar, "_calendar_request", fake_request)
    monkeypatch.setattr(calendar, "_access_token", lambda db, tenant: "token")

    status = client.get(f"{base}/calendar", headers=headers)
    assert status.status_code == 200, status.text
    assert status.json()["connected"] is False

    from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
    from app.infrastructure.persistence.database import SessionLocal
    from app.shared.core.secret_box import encrypt
    from app.shared.core.sessions import resolve_session

    token = headers["Authorization"].split(" ", 1)[1]
    with SessionLocal() as db:
        user = resolve_session(db, token).user
        profile = get_or_create_tenant_profile(db, user.tenant_id)
        profile.google_calendar_refresh_token = encrypt("refresh")
        profile.google_calendar_email = "dueno@gmail.com"
        profile.google_calendar_meet = True
        db.commit()

    created = client.post(
        base,
        headers=headers,
        json={"date": day, "start_time": "11:00", "end_time": "12:00", "client_name": "Laura"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["meeting_url"] == "https://meet.google.com/blade-meet"
    assert any(method == "POST" and (body or {}).get("conferenceData") for method, _url, body in calls)

    moved = client.patch(
        f"{base}/{created.json()['id']}",
        headers=headers,
        json={"date": day, "start_time": "15:00", "end_time": "16:00"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["meeting_url"] == "https://meet.google.com/blade-meet"
    assert any(method == "PATCH" for method, _url, _body in calls)

    deleted = client.delete(f"{base}/{created.json()['id']}", headers=headers)
    assert deleted.status_code == 204, deleted.text
    assert any(method == "DELETE" for method, _url, _body in calls)

    shown = client.get(f"{base}/calendar", headers=headers).json()
    assert shown["connected"] is True
    assert shown["email"] == "dueno@gmail.com"
    assert shown["meet"] is True


@requires_db
def test_existing_room_is_kept_and_a_google_failure_does_not_lose_the_cita(client: TestClient, monkeypatch):
    headers = _owner_headers(client)
    base = "/api/v1/appointments"
    day = _tomorrow()
    room = "https://meet.google.com/sala-fija"

    def fake_request(method, url, token, *, json=None, params=None):
        if url.rstrip("/").endswith("/calendars") and method == "POST":
            return _Response(200, {"id": "citas-omitel"})
        if "/events" not in url:
            return _Response(200, {"id": "citas-omitel"})
        if method == "POST":
            assert "conferenceData" not in (json or {})
            return _Response(500)
        return _Response(200, {"id": "evt"})

    monkeypatch.setattr(calendar, "_calendar_request", fake_request)
    monkeypatch.setattr(calendar, "_access_token", lambda db, tenant: "token")

    from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
    from app.infrastructure.persistence.database import SessionLocal
    from app.shared.core.secret_box import encrypt
    from app.shared.core.sessions import resolve_session

    token = headers["Authorization"].split(" ", 1)[1]
    with SessionLocal() as db:
        user = resolve_session(db, token).user
        profile = get_or_create_tenant_profile(db, user.tenant_id)
        profile.google_calendar_refresh_token = encrypt("refresh")
        profile.google_calendar_meet = True
        db.commit()

    created = client.post(
        base,
        headers=headers,
        json={
            "date": day,
            "start_time": "09:00",
            "end_time": "10:00",
            "client_name": "Mario",
            "meeting_url": room,
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["meeting_url"] == room
    listed = client.get(f"{base}/day", headers=headers, params={"day": day}).json()
    assert [row["client_name"] for row in listed["appointments"]] == ["Mario"]
    client.delete(f"{base}/{created.json()['id']}", headers=headers)


def test_event_title_includes_who_attends():
    tenant = SimpleNamespace(business_name="Blade Studio")
    appointment = SimpleNamespace(
        id=uuid.uuid4(),
        client_name="Ana",
        client_phone="+573001112233",
        notes="",
        meeting_url="",
        staff=SimpleNamespace(name="Luis"),
        starts_at=datetime(2026, 10, 15, 15, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 10, 15, 16, 0, tzinfo=timezone.utc),
    )
    body = calendar._event_body(tenant, appointment, with_meet=True)
    assert body["summary"] == "Ana · Luis"
    assert body["conferenceData"]["createRequest"]["conferenceSolutionKey"]["type"] == "hangoutsMeet"
    assert body["start"]["timeZone"] == "America/Bogota"
