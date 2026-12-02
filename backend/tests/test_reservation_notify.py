from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from app.application.conversations.reservation_notify_service import (
    looks_like_reservation_reply,
    maybe_notify_reservation_data,
)
from app.application.platform.tenant_overrides import normalize_overrides, setting_override


def test_looks_like_reservation_reply_with_labels():
    text = """
* Nombre completo: Ana Pérez
* No. de cédula: 1020304050
* Número móvil con wsp: 3001234567
* Correo: ana@mail.com
* Sede: San Francisco
* Tipo de habitación: Deluxe
* Fecha de hospedaje: 15 de diciembre
* Número de habitaciones: 1
* Número de huéspedes: 2
* Número de noches: 2
* ¿Por cual canal nos encontraste ? (instagram, facebook, Google): instagram
"""
    assert looks_like_reservation_reply(text) is True
    assert looks_like_reservation_reply("hola, ¿cuánto vale?") is False
    assert looks_like_reservation_reply("me interesa") is False


def test_normalize_overrides_keeps_reservation_email():
    clean = normalize_overrides(
        {
            "settings": {"reservation_notify_email": "bajoelcieloglamping@gmail.com"},
            "limits": {"interest_min_client_messages": 3},
        }
    )
    assert clean["settings"]["reservation_notify_email"] == "bajoelcieloglamping@gmail.com"
    assert clean["limits"]["interest_min_client_messages"] == 3


def test_setting_override_reads_email():
    tenant = SimpleNamespace(
        platform_overrides={"settings": {"reservation_notify_email": "a@b.com"}}
    )
    assert setting_override(tenant, "reservation_notify_email") == "a@b.com"
    assert setting_override(SimpleNamespace(platform_overrides=None), "reservation_notify_email") is None


def test_maybe_notify_sends_email(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(
        "app.infrastructure.email.email_service.send_ops_alert_email",
        lambda **kw: sent.append(kw),
    )
    store: dict[str, str] = {}

    class FakeRedis:
        def set(self, key, value, nx=False, ex=None):
            if nx and key in store:
                return False
            store[key] = value
            return True

        def delete(self, key):
            store.pop(key, None)

    monkeypatch.setattr(
        "app.application.conversations.reservation_notify_service.get_redis",
        lambda: FakeRedis(),
    )

    conv_id = uuid4()
    msg_id = uuid4()
    tenant = SimpleNamespace(
        id=uuid4(),
        business_name="Bajo el Cielo Glamping",
        platform_overrides={
            "settings": {"reservation_notify_email": "bajoelcieloglamping@gmail.com"}
        },
    )
    conversation = SimpleNamespace(
        id=conv_id,
        contact_name="Sebastián Rippe",
        contact_phone="lid:123",
        contact_jid="",
    )
    message = SimpleNamespace(
        id=msg_id,
        body=(
            "Nombre completo: Sebastián Rippe\n"
            "No. de cédula: 1234567890\n"
            "Correo: sebas@mail.com\n"
            "Sede: San Francisco\n"
            "Fecha de hospedaje: 20 dic\n"
            "Número de huéspedes: 2\n"
        ),
        created_at=datetime.now(timezone.utc),
    )

    class FakeQuery:
        def __init__(self, rows):
            self._rows = rows

        def filter(self, *a, **k):
            return self

        def order_by(self, *a):
            return self

        def limit(self, n):
            return self

        def all(self):
            return self._rows

    class FakeDb:
        def query(self, *a):
            return FakeQuery(
                [
                    (
                        "Para iniciar con tu reserva regalamos los siguientes datos:\n* Nombre completo:",
                    )
                ]
            )

    assert maybe_notify_reservation_data(
        FakeDb(), tenant=tenant, conversation=conversation, message=message
    )
    assert len(sent) == 1
    assert sent[0]["to_email"] == "bajoelcieloglamping@gmail.com"
    assert "Datos de reserva" in sent[0]["subject"]
    assert str(conv_id) in sent[0]["text"]
    assert "Sebastián" in sent[0]["text"]

    # No reenvía el mismo mensaje.
    assert (
        maybe_notify_reservation_data(
            FakeDb(), tenant=tenant, conversation=conversation, message=message
        )
        is False
    )


def test_maybe_notify_skips_stale_message(monkeypatch):
    monkeypatch.setattr(
        "app.infrastructure.email.email_service.send_ops_alert_email",
        lambda **kw: (_ for _ in ()).throw(AssertionError("no debe enviar")),
    )
    tenant = SimpleNamespace(
        id=uuid4(),
        business_name="Bajo",
        platform_overrides={
            "settings": {"reservation_notify_email": "bajoelcieloglamping@gmail.com"}
        },
    )
    conversation = SimpleNamespace(
        id=uuid4(), contact_name="X", contact_phone="+57300", contact_jid=""
    )
    message = SimpleNamespace(
        id=uuid4(),
        body="Nombre completo: X\nCédula: 1234567\nCorreo: x@y.com\nSede: Minca\n",
        created_at=datetime.now(timezone.utc) - timedelta(hours=2),
    )
    assert (
        maybe_notify_reservation_data(
            SimpleNamespace(), tenant=tenant, conversation=conversation, message=message
        )
        is False
    )
