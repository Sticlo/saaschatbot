"""Los recordatorios de cita no le escriben al cliente."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.conftest import requires_db
from tests.test_ai_followup import _setup

NOW = datetime(2026, 10, 14, 15, 0, tzinfo=timezone.utc)  # 10:00 a. m. en Colombia


def _appointment(db, tenant, client, *, in_hours: float, conversation=None):
    from app.domain.entities import Appointment

    starts = NOW + timedelta(hours=in_hours)
    row = Appointment(
        tenant_id=tenant.id,
        conversation_id=conversation.id if conversation else None,
        starts_at=starts,
        ends_at=starts + timedelta(hours=1),
        client_name=client,
        created_at=NOW - timedelta(hours=24),
    )
    db.add(row)
    db.flush()
    return row


@requires_db
def test_appointment_reminders_never_write_to_the_client(monkeypatch):
    from app.application.appointments import appointment_reminder_service as svc
    from app.application.whatsapp import whatsapp_service
    from app.domain.entities import Conversation
    from app.infrastructure.persistence.database import SessionLocal

    sent: list[str] = []
    monkeypatch.setattr(
        whatsapp_service,
        "send_text_message",
        lambda db, **kw: sent.append(kw["text"]),
    )

    with SessionLocal() as db:
        tenant = _setup(db)
        tenant.profile.appointment_reminders = True
        chat = Conversation(
            tenant_id=tenant.id,
            contact_phone="+573001112233",
            contact_name="Laura",
            last_message_at=NOW - timedelta(hours=1),
        )
        db.add(chat)
        db.flush()
        row = _appointment(db, tenant, "Laura", in_hours=1.5, conversation=chat)
        db.commit()
        assert svc.send_reminder(db, tenant, row, NOW) is False
        assert svc.sweep_once(NOW, gap=None) == 0
        assert sent == []
        assert row.reminder_sent_at is None
        db.rollback()


@requires_db
def test_rescheduling_the_appointment_still_clears_the_old_reminder_mark():
    from app.application.appointments.appointment_service import update_appointment
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        tenant = _setup(db)
        row = _appointment(db, tenant, "Laura", in_hours=1.5)
        row.reminder_sent_at = NOW
        db.flush()
        update_appointment(db, tenant_id=tenant.id, appointment_id=row.id, notes="Trae la foto del corte")
        assert row.reminder_sent_at == NOW

        later = row.starts_at + timedelta(days=1)
        update_appointment(
            db, tenant_id=tenant.id, appointment_id=row.id, starts_at=later, ends_at=later + timedelta(hours=1)
        )
        assert row.reminder_sent_at is None
        db.rollback()
