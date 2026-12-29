"""La agenda muestra todas las citas, las asigna sola y lleva el enlace de la llamada."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.application.ai.ai_appointment_service import assigned_staff_note
from app.application.appointments.appointment_service import clean_meeting_url
from app.application.appointments.staff_notify import build_staff_notice
from tests.conftest import requires_db

ALL_WEEK = [0, 1, 2, 3, 4, 5, 6]
LINK = "https://meet.google.com/blade-sala"


def test_call_link_must_be_a_web_address():
    assert clean_meeting_url("  ") is None
    assert clean_meeting_url(LINK) == LINK
    with pytest.raises(ValueError, match="https://"):
        clean_meeting_url("javascript:alert(1)")
    with pytest.raises(ValueError, match="espacios"):
        clean_meeting_url("https://meet.google.com/a b")


def test_assignment_includes_the_call_link():
    appointment = SimpleNamespace(
        client_name="Ana",
        starts_at=datetime(2026, 10, 14, 16, 30, tzinfo=timezone.utc),
        staff=SimpleNamespace(name="Luis"),
        meeting_url=LINK,
    )
    noted = assigned_staff_note("Listo, quedó agendada.", appointment)
    assert "Te atiende Luis." in noted
    assert f"Enlace: {LINK}" in noted


def test_staff_notice_includes_the_call_link():
    tenant = SimpleNamespace(
        id=uuid.uuid4(),
        business_name="Blade Studio",
        whatsapp_session=SimpleNamespace(instance_name="blade"),
    )
    row = SimpleNamespace(
        staff=SimpleNamespace(name="Luis", phone="+573001112233"),
        client_name="Ana",
        client_phone="",
        notes="",
        meeting_url=LINK,
        starts_at=datetime(2026, 10, 14, 16, 30, tzinfo=timezone.utc),
    )
    # describe_appointment usa la hora local de la cita.
    from app.domain.entities import Appointment

    real = Appointment(
        tenant_id=tenant.id,
        starts_at=row.starts_at,
        ends_at=row.starts_at + timedelta(hours=1),
        client_name="Ana",
        meeting_url=LINK,
    )
    real.staff = row.staff
    notice = build_staff_notice(tenant, real)
    assert notice is not None
    assert f"Enlace: {LINK}" in notice.text


def _owner_headers(client: TestClient) -> dict:
    tag = uuid.uuid4().hex[:8]
    res = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"Estudio {tag}",
            "owner_name": "Dueño",
            "email": f"agenda-{tag}@test.com",
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert res.status_code < 300, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _tomorrow() -> str:
    from app.application.appointments.appointment_service import BOGOTA

    return (datetime.now(BOGOTA).date() + timedelta(days=1)).isoformat()


@requires_db
def test_agenda_shows_everyone_assigns_alone_and_keeps_the_link(client: TestClient):
    headers = _owner_headers(client)
    base = "/api/v1/appointments"
    day = _tomorrow()
    client.put(
        f"{base}/schedule",
        headers=headers,
        json={"open_time": "08:00", "close_time": "18:00", "slot_minutes": 60},
    )
    juan = client.post(f"{base}/staff", headers=headers, json={"name": "Juan", "work_days": ALL_WEEK})
    luis = client.post(
        f"{base}/staff",
        headers=headers,
        json={"name": "Luis", "work_days": ALL_WEEK, "meeting_url": LINK},
    )
    assert juan.status_code == 201, juan.text
    assert luis.status_code == 201, luis.text
    assert luis.json()["meeting_url"] == LINK

    bad = client.post(
        base,
        headers=headers,
        json={
            "date": day,
            "start_time": "09:00",
            "end_time": "10:00",
            "client_name": "Ana",
            "meeting_url": "javascript:alert(1)",
        },
    )
    assert bad.status_code == 400

    first = client.post(
        base,
        headers=headers,
        json={"date": day, "start_time": "09:00", "end_time": "10:00", "client_name": "Ana"},
    )
    second = client.post(
        base,
        headers=headers,
        json={"date": day, "start_time": "09:00", "end_time": "10:00", "client_name": "Bruno"},
    )
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert {first.json()["staff_name"], second.json()["staff_name"]} == {"Juan", "Luis"}
    luis_booking = first.json() if first.json()["staff_name"] == "Luis" else second.json()
    assert luis_booking["meeting_url"] == LINK

    everyone = client.get(f"{base}/day", headers=headers, params={"day": day}).json()
    assert everyone["staff_id"] is None
    assert {row["client_name"] for row in everyone["appointments"]} == {"Ana", "Bruno"}
    assert all(slot["status"] == "free" for slot in everyone["slots"])

    only_luis = client.get(
        f"{base}/day", headers=headers, params={"day": day, "staff_id": luis.json()["id"]}
    ).json()
    assert only_luis["staff_id"] == luis.json()["id"]
    assert [row["client_name"] for row in only_luis["appointments"]] == [luis_booking["client_name"]]

    upcoming = client.get(f"{base}/upcoming", headers=headers).json()
    assert {row["client_name"] for row in upcoming["appointments"]} >= {"Ana", "Bruno"}
    filtered = client.get(
        f"{base}/upcoming", headers=headers, params={"staff_id": juan.json()["id"]}
    ).json()
    assert filtered["staff_id"] == juan.json()["id"]
    assert all(row["staff_name"] == "Juan" for row in filtered["appointments"])

    custom = "https://zoom.us/j/123"
    saved_link = client.patch(
        f"{base}/{luis_booking['id']}",
        headers=headers,
        json={"meeting_url": custom},
    )
    assert saved_link.status_code == 200, saved_link.text
    assert saved_link.json()["meeting_url"] == custom
