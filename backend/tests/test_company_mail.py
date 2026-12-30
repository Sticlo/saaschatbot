"""El aviso de una venta cerrada sale del buzón de la empresa, en manual o cuando la IA cierra."""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from tests.conftest import requires_db
from tests.test_orders import _summary, _tenant_and_chat
from tests.test_phase1 import _register


def _connect_mailbox(db, tenant_id, *, mode="manual"):
    from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
    from app.shared.core.secret_box import encrypt

    profile = get_or_create_tenant_profile(db, tenant_id)
    profile.mail_provider = "microsoft"
    profile.mail_from = "ventas@tienda.test"
    profile.mail_username = "ventas@tienda.test"
    profile.mail_host = "smtp.office365.com"
    profile.mail_port = 587
    profile.mail_password = encrypt("clave-de-prueba")
    profile.mail_mode = mode
    profile.mail_recipients = ["caja@tienda.test"]
    db.flush()
    return profile


def test_the_sale_notice_says_not_to_charge_again():
    from app.application.integrations.company_mail_service import sale_notice_text
    from app.domain.entities import Order, Tenant

    tenant = Tenant(business_name="Tienda Ropa", slug="ropa")
    order = Order(
        items="2 camisetas",
        total="$80.000",
        customer="Laura Gómez",
        contact_phone="+573001112233",
        payment="Transferencia Nequi",
        payment_proof=True,
        status="ready",
    )
    subject, body = sale_notice_text(tenant, order)
    assert subject == "Venta cerrada: Laura Gómez"
    assert "No le cobren otra vez" in body
    assert "comprobante" in body
    assert "+573001112233" in body


def test_a_private_mail_server_is_rejected():
    from app.application.integrations.company_mail_service import MailError, _assert_public_host

    try:
        _assert_public_host("localhost")
    except MailError as exc:
        assert "no se puede usar" in str(exc)
    else:
        raise AssertionError("localhost no debe aceptarse")


@requires_db
def test_the_mailbox_password_never_comes_back(client: TestClient, monkeypatch):
    from app.application.integrations import company_mail_service

    monkeypatch.setattr(company_mail_service, "_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(company_mail_service, "_assert_public_host", lambda host: None)

    auth = _register(client)
    headers = {"Authorization": f"Bearer {auth['access_token']}"}
    saved = client.put(
        "/api/v1/mail",
        json={"mode": "manual", "recipients": ["caja@tienda.test"]},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    connected = client.post(
        "/api/v1/mail/connect",
        json={
            "provider": "microsoft",
            "from_email": "ventas@tienda.test",
            "password": "clave-secreta",
        },
        headers=headers,
    )
    assert connected.status_code == 200, connected.text
    body = connected.json()
    assert body["connected"] is True
    assert body["from_email"] == "ventas@tienda.test"
    assert "password" not in body
    assert "clave-secreta" not in connected.text
    again = client.get("/api/v1/mail", headers=headers)
    assert "clave-secreta" not in again.text
    assert again.json()["mode"] == "manual"
    assert again.json()["recipients"] == ["caja@tienda.test"]


@requires_db
def test_manual_mode_waits_for_a_person_and_ai_mode_sends_when_the_sale_closes(client: TestClient, monkeypatch):
    from app.application.integrations import company_mail_service
    from app.application.orders.order_service import record_ai_order
    from app.infrastructure.persistence.database import SessionLocal

    sent: list[tuple] = []

    def fake_deliver(profile, recipients, subject, body):
        sent.append((profile.mail_from, tuple(recipients), subject, body))

    monkeypatch.setattr(company_mail_service, "deliver", fake_deliver)

    auth = _register(client)
    headers = {"Authorization": f"Bearer {auth['access_token']}"}
    tenant_id = uuid.UUID(client.get("/api/v1/tenants/me", headers=headers).json()["id"])

    with SessionLocal() as db:
        _connect_mailbox(db, tenant_id, mode="manual")
        tenant, chat = _tenant_and_chat(db, tenant_id)
        order = record_ai_order(db, tenant, chat, _summary(paid=True))
        order_id = str(order.id)
        db.commit()

    listed = client.get("/api/v1/orders", headers=headers).json()
    assert listed[0]["status"] == "ready"
    assert listed[0]["mail_notice_sent_at"] is None
    assert sent == []

    paid = client.patch(f"/api/v1/orders/{order_id}", json={"status": "ready"}, headers=headers)
    assert paid.status_code == 200, paid.text
    assert paid.json()["mail_notice_sent_at"] is None
    assert sent == []

    manual = client.post(f"/api/v1/mail/orders/{order_id}", headers=headers)
    assert manual.status_code == 200, manual.text
    assert manual.json()["mail_notice_sent_at"]
    assert len(sent) == 1
    assert sent[0][0] == "ventas@tienda.test"
    assert sent[0][1] == ("caja@tienda.test",)
    assert "No le cobren otra vez" in sent[0][3]

    again = client.post(f"/api/v1/mail/orders/{order_id}", headers=headers)
    assert again.status_code == 400
    assert len(sent) == 1

    auth_ai = _register(client)
    headers_ai = {"Authorization": f"Bearer {auth_ai['access_token']}"}
    tenant_ai = uuid.UUID(client.get("/api/v1/tenants/me", headers=headers_ai).json()["id"])
    with SessionLocal() as db:
        _connect_mailbox(db, tenant_ai, mode="ai")
        tenant, chat = _tenant_and_chat(db, tenant_ai)
        order = record_ai_order(db, tenant, chat, _summary())
        pending_id = str(order.id)
        db.commit()

    assert client.patch(f"/api/v1/orders/{pending_id}", json={"status": "pending"}, headers=headers_ai).status_code == 200
    assert sent == sent[:1]

    closed = client.patch(f"/api/v1/orders/{pending_id}", json={"status": "ready"}, headers=headers_ai)
    assert closed.status_code == 200, closed.text
    assert closed.json()["mail_notice_sent_at"]
    assert len(sent) == 2
    assert "Venta cerrada" in sent[1][2]


@requires_db
def test_a_business_cannot_mail_another_business_order(client: TestClient, monkeypatch):
    from app.application.integrations import company_mail_service
    from app.application.orders.order_service import record_ai_order
    from app.infrastructure.persistence.database import SessionLocal

    monkeypatch.setattr(company_mail_service, "deliver", lambda *args, **kwargs: None)
    auth = _register(client)
    headers = {"Authorization": f"Bearer {auth['access_token']}"}
    tenant_id = uuid.UUID(client.get("/api/v1/tenants/me", headers=headers).json()["id"])
    with SessionLocal() as db:
        _connect_mailbox(db, tenant_id)
        tenant, chat = _tenant_and_chat(db, tenant_id)
        order_id = str(record_ai_order(db, tenant, chat, _summary(paid=True)).id)
        db.commit()

    other = _register(client)
    other_headers = {"Authorization": f"Bearer {other['access_token']}"}
    assert client.post(f"/api/v1/mail/orders/{order_id}", headers=other_headers).status_code == 404
