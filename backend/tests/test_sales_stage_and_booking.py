"""Interés por etapa de venta (sin traspaso brusco) y citas agendadas por la IA."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.application.ai.ai_appointment_service import (
    BookingContext,
    BookSlotRequest,
    append_appointment_instructions,
    parse_book_slot,
)
from app.application.ai.ai_classifier_service import classify_inbound_message
from app.application.ai.ai_qualify_service import detect_closing_intent, detect_interest_signal
from app.application.ai.ai_shortcut_service import AiGeneratedReply, parse_ai_reply
from tests.conftest import requires_db

CATALOG = {
    "id": "cat-1",
    "label": "Catálogo",
    "type": "document",
    "file_path": "assets/x/cat.pdf",
    "file_name": "catalogo.pdf",
}


def test_reply_carries_sales_stage():
    raw = json.dumps({"message": "¡De una!", "shortcut_id": None, "stage": "cierre"})
    assert parse_ai_reply(raw, valid_ids=frozenset()).stage == "cierre"
    raw = json.dumps({"message": "Hola", "stage": "loquesea"})
    assert parse_ai_reply(raw, valid_ids=frozenset()).stage == "conversando"


def test_reply_carries_the_product_the_customer_chose():
    raw = json.dumps({"message": "¡Hermoso! El Paquete Baby Shower Rosa cuesta $450.000", "chosen": "Paquete  Baby Shower Rosa"})
    assert parse_ai_reply(raw, valid_ids=frozenset()).chosen == "Paquete Baby Shower Rosa"
    for empty in ("", None, "null", 3):
        assert parse_ai_reply(json.dumps({"message": "Hola", "chosen": empty}), valid_ids=frozenset()).chosen == ""


def test_choosing_from_a_catalog_screenshot_alerts_the_owner(monkeypatch):
    from app.application.ai import ai_service as svc

    sent = []
    monkeypatch.setattr(svc, "_send_sales_alert", lambda tenant, **kw: sent.append(kw))
    monkeypatch.setattr(svc, "publish_conversation_updated", lambda *_a, **_kw: None)
    monkeypatch.setattr(svc, "_contact_label", lambda _c: "Laura")
    monkeypatch.setattr(svc, "_contact_line", lambda _c: "Cliente: Laura")
    tenant = SimpleNamespace(id=uuid.uuid4(), business_name="Rino Eventos")
    conversation = SimpleNamespace(id=uuid.uuid4(), interest_status="none", client_notes="Es para su hermana\nTemática rosa")
    message = SimpleNamespace(content="me gustó este", transcript="Pantallazo del catálogo: Paquete Baby Shower Rosa $450.000")

    svc._apply_stage(
        None, tenant=tenant, conversation=conversation, message=message,
        stage="interesado", chosen="Paquete Baby Shower Rosa",
    )

    assert len(sent) == 1
    assert "eligió *Paquete Baby Shower Rosa*" in sent[0]["text"]
    assert "Lo que sabemos: Es para su hermana · Temática rosa" in sent[0]["text"]
    assert f"👉 Abrir el chat: " in sent[0]["text"]
    assert f"/panel?chat={conversation.id}" in sent[0]["text"]
    assert conversation.interest_status == "interested"

    sent.clear()
    svc._apply_stage(None, tenant=tenant, conversation=conversation, message=message, stage="interesado")
    assert sent == []


def test_interested_backlog_alert_links_each_chat():
    from app.application.conversations.interest_alert_service import MAX_NAMES_IN_ALERT, build_alert_text

    pending = [
        SimpleNamespace(id=uuid.uuid4(), contact_name=f"Cliente {i}", contact_phone="", contact_jid="")
        for i in range(MAX_NAMES_IN_ALERT + 2)
    ]
    text = build_alert_text("Rino Eventos", pending)
    for conv in pending[:MAX_NAMES_IN_ALERT]:
        assert f"/panel?chat={conv.id}" in text
    for conv in pending[MAX_NAMES_IN_ALERT:]:
        assert str(conv.id) not in text
    assert "…y 2 más" in text


def test_reply_format_asks_for_the_chosen_product():
    from app.application.ai.ai_shortcut_service import reply_format_instruction

    text = reply_format_instruction(has_shortcuts=False, booking_enabled=False)
    assert '"chosen":""' in text
    assert "me gustó este" in text


def test_broken_json_never_reaches_the_customer():
    raw = '{"message": "Claro, te cuento 😊", "stage": "interesado", '
    assert parse_ai_reply(raw, valid_ids=frozenset()).message == "Claro, te cuento 😊"


def test_invalid_escape_from_the_model_still_reads_the_message():
    raw = (
        r'{"message":"Llegas fácil por Palacé.\Sobre parqueadero: no hay propio.\n\n¿Para qué fechas?",'
        r'"shortcut_id":null,"stage":"interesado","notes":"Pregunta por parqueadero."}'
    )
    reply = parse_ai_reply(raw, valid_ids=frozenset())
    assert reply.message == "Llegas fácil por Palacé.\nSobre parqueadero: no hay propio.\n\n¿Para qué fechas?"
    assert reply.stage == "interesado"


def test_unreadable_json_is_not_sent_as_text():
    raw = '{"message": 12, "stage": '
    assert parse_ai_reply(raw, valid_ids=frozenset()).message == ""


def test_interest_and_closing_signals():
    assert detect_interest_signal("¿Me pasas el catálogo?") is True
    assert detect_interest_signal("Voy para Cartagena") is False
    assert detect_interest_signal("Me interesa saber más") is False
    assert detect_closing_intent("Me interesa") is False
    assert detect_closing_intent("Listo, ¿cómo pago?") is True


def test_paso_only_counts_as_rejection_alone():
    assert classify_inbound_message("yo paso, gracias")["category"] == "no_interesado"
    assert classify_inbound_message("paso mañana por la tienda")["category"] != "no_interesado"


def test_book_slot_without_end_uses_the_free_block():
    keys = frozenset({("2026-10-06", "10:00", "11:00")})
    slot = parse_book_slot({"date": "2026-10-06", "start": "10:00"}, valid_keys=keys)
    assert slot == BookSlotRequest(date="2026-10-06", start="10:00", end="11:00", notes="")


def test_booking_prompt_groups_slots_and_mentions_existing():
    slots = [
        {"date": "2026-10-06", "start": "09:00", "end": "10:00", "label": "Mañana 09:00–10:00"},
        {"date": "2026-10-06", "start": "10:00", "end": "11:00", "label": "Mañana 10:00–11:00"},
        {"date": "2026-10-07", "start": "09:00", "end": "10:00", "label": "Mié 09:00–10:00"},
    ]
    out = append_appointment_instructions("Base", slots, existing_appointment="Mañana a las 15:00")
    assert "- Mañana (2026-10-06): 09:00, 10:00" in out
    assert "- Mié (2026-10-07): 09:00" in out
    assert "cada cita dura 60 min" in out
    assert "ya tiene cita: Mañana a las 15:00" in out
    assert "move_slot" in out
    assert "cancel_slot" in out


def test_stage_rules():
    from app.application.ai.ai_service import _resolve_stage

    def msg(body):
        return SimpleNamespace(body=body, transcript=None)

    sent_catalog = AiGeneratedReply(message="Te lo paso 👇", shortcut_id="cat-1")
    assert _resolve_stage(sent_catalog, message=msg("hola"), shortcuts=[CATALOG], booking=None) == "interesado"

    plain = AiGeneratedReply(message="Claro")
    assert _resolve_stage(plain, message=msg("Listo, ¿cómo pago?"), shortcuts=[], booking=None) == "cierre"
    assert _resolve_stage(plain, message=msg("¿Cuánto cuesta?"), shortcuts=[], booking=None) == "conversando"

    booking = BookingContext(free_slots=[])
    wants_slot = AiGeneratedReply(message="Tengo a las 3", stage="cierre")
    assert (
        _resolve_stage(wants_slot, message=msg("Quiero agendar una cita"), shortcuts=[], booking=booking)
        == "interesado"
    )


def _seed(db, *, body: str, profile_kwargs: dict | None = None, alert_recipients: list | None = None):
    from app.domain.entities import Conversation, Message, Tenant, TenantProfile, WhatsAppSession
    from app.domain.entities.enums import AiMode, MessageDirection, MessageSource, WhatsAppStatus

    tenant = Tenant(
        business_name="KatShoes Test",
        slug=f"t-{uuid.uuid4().hex[:8]}",
        ai_global_enabled=True,
        whatsapp_status=WhatsAppStatus.CONNECTED.value,
    )
    db.add(tenant)
    db.flush()
    db.add(
        TenantProfile(
            tenant_id=tenant.id,
            ai_mode=AiMode.QUALIFY.value,
            alert_recipients=alert_recipients or [],
            **(profile_kwargs or {}),
        )
    )
    db.add(
        WhatsAppSession(
            tenant_id=tenant.id,
            instance_name=f"inst_{uuid.uuid4().hex[:8]}",
            status=WhatsAppStatus.CONNECTED.value,
        )
    )
    conv = Conversation(
        tenant_id=tenant.id,
        contact_phone=f"+57300{uuid.uuid4().int % 10_000_000:07d}",
        contact_name="Laura",
        ai_active=True,
        mode="auto",
        bait_sent=True,
        whatsapp_connection_id=uuid.uuid4(),
    )
    db.add(conv)
    db.flush()
    msg = Message(
        tenant_id=tenant.id,
        conversation_id=conv.id,
        direction=MessageDirection.IN.value,
        source=MessageSource.CONTACT.value,
        body=body,
        status="received",
    )
    db.add(msg)
    db.commit()
    return tenant, conv, msg


def _run(db, tenant, conv, msg):
    from app.application.ai.ai_service import process_ai_reply

    ok = process_ai_reply(db, tenant_id=tenant.id, conversation_id=conv.id, message_id=msg.id)
    db.commit()
    db.refresh(conv)
    return ok


@requires_db
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_asking_for_catalog_marks_interested_and_keeps_ai_helping(_sleep, mock_generate, mock_send):
    from app.infrastructure.persistence.database import SessionLocal

    mock_generate.return_value = AiGeneratedReply(message="¡Claro! Te lo paso 👇", shortcut_id="cat-1")
    with SessionLocal() as db:
        tenant, conv, msg = _seed(
            db, body="¿Me puedes enviar el catálogo?", profile_kwargs={"quick_shortcuts": [CATALOG]}
        )
        assert _run(db, tenant, conv, msg) is True

    mock_send.assert_called_once()
    assert conv.interest_status == "interested"
    assert conv.mode == "auto"
    assert conv.ai_active is True


def _seed_after_bot(db, *, bot_said: str, client_says: str):
    from datetime import timezone

    from app.domain.entities import Message

    tenant, conv, msg = _seed(db, body=client_says)
    now = datetime.now(timezone.utc)
    msg.created_at = now
    db.add(
        Message(
            tenant_id=tenant.id,
            conversation_id=conv.id,
            direction="out",
            source="bot",
            body=bot_said,
            status="sent",
            created_at=now - timedelta(minutes=1),
        )
    )
    db.commit()
    return tenant, conv, msg


@requires_db
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_ok_after_we_promised_something_gets_an_answer(_sleep, mock_generate, mock_send):
    from app.infrastructure.persistence.database import SessionLocal

    mock_generate.return_value = AiGeneratedReply(message="A las 2:00 están libres Sebastian y Luis. ¿Con cuál?")
    with SessionLocal() as db:
        tenant, conv, msg = _seed_after_bot(
            db,
            bot_said="Déjame revisarte si a las 2:00 hay otro profesional libre y ya te confirmo en un momentico.",
            client_says="Ok",
        )
        assert _run(db, tenant, conv, msg) is True

    mock_send.assert_called_once()


@requires_db
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_ok_to_a_goodbye_is_left_alone(_sleep, mock_generate, mock_send):
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        tenant, conv, msg = _seed_after_bot(db, bot_said="Listo, nos vemos el 21 👋", client_says="Ok")
        assert _run(db, tenant, conv, msg) is True

    mock_generate.assert_not_called()
    mock_send.assert_not_called()


MENU_IMAGE = {"id": "menu-1", "label": "menu", "type": "image", "image_path": "assets/x/menu.png"}


@requires_db
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_ai_that_promises_the_menu_actually_sends_it(_sleep, mock_generate, mock_send):
    from app.infrastructure.persistence.database import SessionLocal

    mock_generate.return_value = AiGeneratedReply(message="Claro, Sebastián. Te lo envío ahora mismo.")
    with SessionLocal() as db:
        tenant, conv, msg = _seed(
            db, body="Si me gustaría ver el menu", profile_kwargs={"quick_shortcuts": [MENU_IMAGE]}
        )
        assert _run(db, tenant, conv, msg) is True

    assert mock_send.call_args.kwargs["reply"].shortcut_id == "menu-1"
    assert mock_send.call_args.kwargs["allow_resend"] is False


@requires_db
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_question_marks_get_an_answer_and_allow_resending(_sleep, mock_generate, mock_send):
    from app.infrastructure.persistence.database import SessionLocal

    mock_generate.return_value = AiGeneratedReply(message="¡Perdón! Aquí tienes el menú 👇", shortcut_id="menu-1")
    with SessionLocal() as db:
        tenant, conv, msg = _seed(db, body="???", profile_kwargs={"quick_shortcuts": [MENU_IMAGE]})
        assert _run(db, tenant, conv, msg) is True

    mock_generate.assert_called_once()
    assert mock_send.call_args.kwargs["allow_resend"] is True


@requires_db
@patch("app.application.conversations.interest_alert_service.send_alert")
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_closing_alerts_owner_and_dispatch_and_keeps_attending(_sleep, mock_generate, mock_send, mock_alert):
    from app.infrastructure.persistence.database import SessionLocal

    mock_generate.return_value = AiGeneratedReply(
        message="¡De una! Dame un momentico y te confirmo 🙌", stage="cierre"
    )
    with SessionLocal() as db:
        tenant, conv, msg = _seed(
            db,
            body="Me llevo los blancos en talla 38",
            alert_recipients=[
                {"name": "Dueña", "phone": "+573001234567", "scope": "all"},
                {"name": "Carlos", "phone": "+573005556644", "scope": "sales"},
            ],
        )
        assert _run(db, tenant, conv, msg) is True

    sent_reply = mock_send.call_args.kwargs["reply"]
    assert "asesor" not in sent_reply.message.lower()
    assert sent_reply.message == "¡De una! Por aquí mismo te confirmo 🙌"
    assert conv.interest_status == "interested"
    assert conv.mode == "auto"
    assert conv.ai_active is True
    assert sorted(c.args[1] for c in mock_alert.call_args_list) == ["+573001234567", "+573005556644"]
    text = mock_alert.call_args.args[2]
    assert "ya quiere comprar" in text
    assert "apenas le escribas, se aparta" in text
    assert "Me llevo los blancos en talla 38" in text
    assert "Cliente: Laura · " in text


@requires_db
@patch("app.application.conversations.interest_alert_service.send_alert")
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_client_asks_for_an_appointment_with_agenda_off_so_owner_learns_to_turn_it_on(
    _sleep, mock_generate, _send, mock_alert
):
    from app.infrastructure.persistence.database import SessionLocal

    mock_generate.return_value = AiGeneratedReply(
        message="¡Qué bueno, Juan! ¿Qué día te queda bien? Te confirmo con el equipo 🙌", stage="cierre"
    )
    with SessionLocal() as db:
        tenant, conv, msg = _seed(
            db, body="Me siento interesado, cómo puedo agendar o contratarte", alert_recipients=OWNER_ONLY
        )
        assert _run(db, tenant, conv, msg) is True

    assert "La IA agenda citas sola" in mock_alert.call_args.args[2]


@requires_db
@patch("app.application.conversations.interest_alert_service.send_alert")
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_no_agenda_tip_when_the_client_is_buying_a_product(_sleep, mock_generate, _send, mock_alert):
    from app.infrastructure.persistence.database import SessionLocal

    mock_generate.return_value = AiGeneratedReply(message="¡De una! Dame un momentico y te confirmo 🙌", stage="cierre")
    with SessionLocal() as db:
        tenant, conv, msg = _seed(db, body="Me llevo los blancos en talla 38", alert_recipients=OWNER_ONLY)
        assert _run(db, tenant, conv, msg) is True

    assert "ya quiere comprar" in mock_alert.call_args.args[2]
    assert "La IA agenda citas sola" not in mock_alert.call_args.args[2]


OWNER_ONLY = [{"name": "Dueña", "phone": "+573001234567", "scope": "all"}]


def _tomorrow_iso() -> str:
    from app.application.appointments.appointment_service import BOGOTA

    return (datetime.now(BOGOTA).date() + timedelta(days=1)).isoformat()


@requires_db
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_ai_books_a_free_slot_when_enabled(_sleep, mock_generate, mock_send):
    from app.domain.entities import Appointment
    from app.infrastructure.persistence.database import SessionLocal

    day = _tomorrow_iso()
    mock_generate.return_value = AiGeneratedReply(
        message="¡Listo! Te agendé mañana a las 10:00 ✅",
        book_slot=BookSlotRequest(date=day, start="10:00", end="11:00", notes="limpieza"),
        stage="interesado",
    )
    with SessionLocal() as db:
        tenant, conv, msg = _seed(
            db, body="Quiero una cita mañana a las 10", profile_kwargs={"ai_booking_enabled": True}
        )
        assert _run(db, tenant, conv, msg) is True
        booking = mock_generate.call_args.kwargs["booking"]
        assert any(s["date"] == day and s["start"] == "10:00" for s in booking.free_slots)
        rows = db.query(Appointment).filter(Appointment.conversation_id == conv.id).all()

    assert len(rows) == 1
    assert rows[0].notes == "limpieza"
    assert conv.interest_status == "interested"
    assert conv.mode == "auto"
    assert "agendé" in mock_send.call_args.kwargs["reply"].message


@requires_db
@patch("app.application.appointments.google_calendar_service.sync_appointment_calendar")
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_ai_moves_and_cancels_the_existing_appointment(_sleep, mock_generate, mock_send, mock_calendar):
    from app.application.appointments.appointment_service import BOGOTA, create_appointment, parse_slot_to_datetimes
    from app.domain.entities import Appointment, Message
    from app.domain.entities.enums import MessageDirection, MessageSource
    from app.infrastructure.persistence.database import SessionLocal

    day = _tomorrow_iso()
    with SessionLocal() as db:
        tenant, conv, msg = _seed(
            db, body="Pásala a las 11", profile_kwargs={"ai_booking_enabled": True}
        )
        starts, ends = parse_slot_to_datetimes(datetime.fromisoformat(day).date(), "10:00", "11:00")
        create_appointment(
            db,
            tenant_id=tenant.id,
            starts_at=starts,
            ends_at=ends,
            client_name="Laura",
            conversation_id=conv.id,
        )
        db.commit()
        mock_generate.return_value = AiGeneratedReply(
            message="Listo, quedó mañana a las 11:00.",
            move_slot=BookSlotRequest(date=day, start="11:00", end="12:00"),
        )
        assert _run(db, tenant, conv, msg) is True
        row = db.query(Appointment).filter(Appointment.conversation_id == conv.id).one()
        assert row.starts_at.astimezone(BOGOTA).strftime("%H:%M") == "11:00"
        assert mock_calendar.call_args.kwargs.get("deleted") is not True

        cancel_msg = Message(
            tenant_id=tenant.id,
            conversation_id=conv.id,
            direction=MessageDirection.IN.value,
            source=MessageSource.CONTACT.value,
            body="Cancélala",
            status="received",
        )
        db.add(cancel_msg)
        db.commit()
        db.refresh(cancel_msg)
        mock_generate.return_value = AiGeneratedReply(message="Listo, cancelé la cita.", cancel_slot=True)
        assert _run(db, tenant, conv, cancel_msg) is True
        assert db.query(Appointment).filter(Appointment.conversation_id == conv.id).count() == 0
        assert mock_calendar.call_args.kwargs.get("deleted") is True


@requires_db
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_taken_slot_offers_alternatives_instead_of_confirming(_sleep, mock_generate, mock_send):
    from app.application.appointments.appointment_service import create_appointment, parse_slot_to_datetimes
    from app.domain.entities import Appointment
    from app.infrastructure.persistence.database import SessionLocal

    day = _tomorrow_iso()
    mock_generate.return_value = AiGeneratedReply(
        message="¡Listo! Te agendé ✅",
        book_slot=BookSlotRequest(date=day, start="10:00", end="11:00"),
    )
    with SessionLocal() as db:
        tenant, conv, msg = _seed(
            db, body="Quiero una cita mañana a las 10", profile_kwargs={"ai_booking_enabled": True}
        )
        starts, ends = parse_slot_to_datetimes(datetime.fromisoformat(day).date(), "10:00", "11:00")
        create_appointment(db, tenant_id=tenant.id, starts_at=starts, ends_at=ends, client_name="Otra")
        db.commit()
        assert _run(db, tenant, conv, msg) is True
        mine = db.query(Appointment).filter(Appointment.conversation_id == conv.id).count()

    assert mine == 0
    text = mock_send.call_args.kwargs["reply"].message
    assert "se acaba de ocupar" in text
    assert "agendé" not in text


@requires_db
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_booking_stays_off_by_default(_sleep, mock_generate, mock_send):
    from app.infrastructure.persistence.database import SessionLocal

    mock_generate.return_value = AiGeneratedReply(message="Hola 😊")
    with SessionLocal() as db:
        tenant, conv, msg = _seed(db, body="hola")
        _run(db, tenant, conv, msg)
    assert mock_generate.call_args.kwargs["booking"] is None


@requires_db
def test_past_slots_of_today_are_not_offered():
    from app.application.appointments.appointment_service import BOGOTA, collect_upcoming_free_slots
    from app.domain.entities import Tenant, TenantProfile
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        tenant = Tenant(business_name="Spa", slug=f"spa-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        db.flush()
        db.add(TenantProfile(tenant_id=tenant.id))
        db.flush()
        now = datetime.now(BOGOTA).replace(hour=12, minute=10, second=0, microsecond=0)
        slots = collect_upcoming_free_slots(db, tenant_id=tenant.id, days=1, limit=50, now=now)
        db.rollback()

    assert slots
    assert slots[0]["start"] == "13:00"


def test_dates_the_client_asks_for_are_understood():
    from datetime import date

    from app.application.ai.ai_appointment_service import requested_dates

    today = date(2026, 10, 7)
    assert requested_dates("quiero agendar para el 15 de octubre", today) == [date(2026, 10, 15)]
    assert requested_dates("octubre 15 porfa", today) == [date(2026, 10, 15)]
    assert requested_dates("el 15/10", today) == [date(2026, 10, 15)]
    assert requested_dates("pero quiero para el 15", today) == [date(2026, 10, 15)]
    assert requested_dates("el 3", today) == [date(2026, 11, 3)]
    assert requested_dates("el 2 de noviembre a las 3", today) == [date(2026, 11, 2)]
    assert requested_dates("el 15 de septiembre", today) == []  # sería 2027: muy lejos
    assert requested_dates("31 de noviembre", today) == []
    assert requested_dates("a las 3 pm", today) == []
    assert requested_dates("talla 38, 2 pares", today) == []


def test_prompt_says_how_far_the_list_goes_so_the_ai_never_calls_a_later_day_full():
    slots = [{"date": "2026-10-08", "start": "09:00", "end": "10:00", "label": "Mañana 09:00–10:00"}]
    out = append_appointment_instructions(
        "Base", slots, covered_until="2026-10-20", extra_days=("2026-11-02",)
    )
    assert "todos los días hasta el 2026-10-20 y además el 2026-11-02" in out
    assert "NO digas que está llena" in out
    assert "Nunca inventes otros" in out


def _spanish_date(day) -> str:
    months = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
              "septiembre", "octubre", "noviembre", "diciembre"]
    return f"{day.day} de {months[day.month - 1]}"


@requires_db
@patch("app.application.ai.ai_service.send_reply_with_shortcut")
@patch("app.application.ai.ai_service.generate_qualify_reply")
@patch("app.application.ai.ai_service.time.sleep", return_value=None)
def test_ai_sees_the_free_slots_of_a_far_date_the_client_asks_for(_sleep, mock_generate, mock_send):
    from app.application.appointments.appointment_service import BOGOTA
    from app.infrastructure.persistence.database import SessionLocal

    far = datetime.now(BOGOTA).date() + timedelta(days=30)
    mock_generate.return_value = AiGeneratedReply(message="Déjame revisar 😊")
    with SessionLocal() as db:
        tenant, conv, msg = _seed(
            db,
            body=f"quiero agendar para el {_spanish_date(far)}",
            profile_kwargs={"ai_booking_enabled": True},
        )
        _run(db, tenant, conv, msg)
    booking = mock_generate.call_args.kwargs["booking"]
    assert far.isoformat() in booking.extra_days
    assert any(s["date"] == far.isoformat() for s in booking.free_slots)
    covered = datetime.now(BOGOTA).date() + timedelta(days=13)
    assert booking.covered_until == covered.isoformat()
    assert any(s["date"] == covered.isoformat() for s in booking.free_slots)


@requires_db
def test_short_slots_are_not_cut_off_after_a_few_days():
    from app.application.appointments.appointment_service import BOGOTA, collect_upcoming_free_slots
    from app.domain.entities import Tenant, TenantProfile
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        tenant = Tenant(business_name="Uñas", slug=f"nails-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        db.flush()
        db.add(TenantProfile(tenant_id=tenant.id, schedule_slot_minutes=15))
        db.flush()
        slots = collect_upcoming_free_slots(db, tenant_id=tenant.id, days=14, limit=None)
        db.rollback()

    last_day = (datetime.now(BOGOTA).date() + timedelta(days=13)).isoformat()
    assert any(s["date"] == last_day for s in slots)


@requires_db
def test_schedule_api_toggles_ai_booking(client: TestClient):
    tag = uuid.uuid4().hex[:8]
    res = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"Spa {tag}",
            "owner_name": "Dueña",
            "email": f"spa-{tag}@test.com",
            "password": "password123",
            "accept_legal": True,
        },
    )
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    assert client.get("/api/v1/appointments/schedule", headers=headers).json()["ai_booking_enabled"] is False

    saved = client.put(
        "/api/v1/appointments/schedule",
        headers=headers,
        json={"open_time": "09:00", "close_time": "17:00", "slot_minutes": 30, "ai_booking_enabled": True},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["ai_booking_enabled"] is True
    assert client.get("/api/v1/appointments/schedule", headers=headers).json()["ai_booking_enabled"] is True


@requires_db
def test_first_team_member_turns_on_ai_booking_but_never_overrides_the_owner(client: TestClient):
    tag = uuid.uuid4().hex[:8]
    res = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"Barbería {tag}",
            "owner_name": "Dueño",
            "email": f"barber-{tag}@test.com",
            "password": "password123",
            "accept_legal": True,
        },
    )
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    schedule = "/api/v1/appointments/schedule"
    assert client.get(schedule, headers=headers).json()["ai_booking_enabled"] is False

    first = client.post(
        "/api/v1/appointments/staff", headers=headers, json={"name": "Mateo", "work_days": [0, 1, 2, 3, 4, 5]}
    )
    assert first.status_code == 201, first.text
    assert client.get(schedule, headers=headers).json()["ai_booking_enabled"] is True

    client.put(
        schedule,
        headers=headers,
        json={"open_time": "09:00", "close_time": "19:00", "slot_minutes": 60, "ai_booking_enabled": False},
    )
    second = client.post(
        "/api/v1/appointments/staff", headers=headers, json={"name": "Juan", "work_days": [0, 1, 2, 3, 4, 5]}
    )
    assert second.status_code == 201, second.text
    assert client.get(schedule, headers=headers).json()["ai_booking_enabled"] is False
