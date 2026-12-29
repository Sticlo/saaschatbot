"""Siigo queda en Escala: conecta la cuenta, factura un pedido pagado y no devuelve la llave."""
from __future__ import annotations

import base64
import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.application.integrations import siigo_service
from tests.conftest import requires_db

pytestmark = requires_db

USERNAME = "duena@siigo.test"
ACCESS_KEY = "llave-siigo-" + ("k" * 16)
PDF = b"%PDF-1.4 siigo-test"


class FakeResponse:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self._payload = payload
        self.content = b"{}" if payload is not None else b""

    def json(self):
        return self._payload


def _register(client: TestClient) -> dict:
    tag = uuid.uuid4().hex[:8]
    email = f"siigo-{tag}@test.com"
    response = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"Tienda {tag}",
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


def _paid_order(email: str, *, status: str = "ready") -> str:
    from app.domain.entities import Order, User
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        order = Order(
            tenant_id=user.tenant_id,
            items="2 camisetas negras",
            total="$80.000",
            customer="Laura Gómez",
            contact_name="Laura",
            contact_phone="3006003344",
            delivery="Calle 10 #20-30, Bogotá",
            payment="Transferencia",
            status=status,
        )
        db.add(order)
        db.commit()
        return str(order.id)


CALLS: list[tuple[str, str]] = []


def _fake_http(method, url, *, headers, json=None, params=None):
    CALLS.append((method, url))
    assert headers.get("Partner-Id") == "Omitel"
    if url.endswith("/auth"):
        assert json == {"username": USERNAME, "access_key": ACCESS_KEY}
        return FakeResponse(200, {"access_token": "tok-siigo", "expires_in": 86400, "token_type": "Bearer"})
    assert headers.get("Authorization") == "Bearer tok-siigo"
    if url.endswith("/v1/document-types"):
        return FakeResponse(200, [{"id": 22, "name": "Factura electrónica", "electronic": True}])
    if url.endswith("/v1/users"):
        return FakeResponse(200, [{"id": 629, "first_name": "Ana", "last_name": "Ruiz"}])
    if url.endswith("/v1/payment-types"):
        return FakeResponse(200, [{"id": 5636, "name": "Efectivo", "due_date": False}])
    if url.endswith("/v1/taxes"):
        return FakeResponse(200, [{"id": 13156, "name": "IVA 19%", "type": "IVA", "percentage": 19}])
    if url.endswith("/v1/products"):
        return FakeResponse(200, {"pagination": {"total_results": 1}, "results": [{"code": "CAM-1", "name": "Camiseta", "active": True}]})
    if url.endswith("/v1/customers"):
        return FakeResponse(200, {"results": []})
    if method == "POST" and url.endswith("/v1/invoices"):
        assert json["stamp"]["send"] is True
        assert json["customer"]["identification"] == "10203040"
        assert json["items"][0]["code"] == "CAM-1"
        assert json["items"][0]["taxed_price"] == 80000
        assert json["payments"][0]["value"] == 80000
        return FakeResponse(201, {
            "id": "63f918c2-ca65-4edc-a7db-66bcdd5159fb",
            "name": "FV-2-25",
            "number": 25,
            "total": 80000,
            "stamp": {"status": "Accepted", "cufe": "cufe-test", "errors": ""},
        })
    if url.endswith("/pdf"):
        return FakeResponse(200, {"id": "63f918c2-ca65-4edc-a7db-66bcdd5159fb", "cufe": "cufe-test", "base64": base64.b64encode(PDF).decode()})
    if "/v1/invoices/" in url:
        return FakeResponse(200, {
            "id": "63f918c2-ca65-4edc-a7db-66bcdd5159fb",
            "name": "FV-2-25",
            "total": 80000,
            "stamp": {"status": "Accepted", "cufe": "cufe-test"},
        })
    return FakeResponse(404, {"Errors": [{"Message": "no encontrado"}]})


def test_basico_pro_and_actual_cannot_connect_siigo(client: TestClient):
    for slug in ("basico", "pro", "actual"):
        account = _register(client)
        _pay(account["email"], slug)
        summary = client.get("/api/v1/subscriptions/me", headers=account["headers"]).json()
        assert summary["siigo_allowed"] is False
        blocked = client.post(
            "/api/v1/siigo/connect",
            headers=account["headers"],
            json={"username": USERNAME, "access_key": ACCESS_KEY},
        )
        assert blocked.status_code == 403
        assert blocked.json()["detail"] == "Conectar Siigo va en el plan Escala."


def test_escala_connects_siigo_and_hides_the_key(client: TestClient, monkeypatch):
    monkeypatch.setattr(siigo_service, "_http", _fake_http)
    account = _register(client)
    _pay(account["email"], "escala")
    summary = client.get("/api/v1/subscriptions/me", headers=account["headers"]).json()
    assert summary["siigo_allowed"] is True
    connected = client.post(
        "/api/v1/siigo/connect",
        headers=account["headers"],
        json={"username": USERNAME, "access_key": ACCESS_KEY},
    )
    assert connected.status_code == 200, connected.text
    body = connected.json()
    assert body["connected"] is True
    assert body["username"] == USERNAME
    assert body["defaults"]["product_code"] == "CAM-1"
    assert "access_key" not in body
    assert ACCESS_KEY not in connected.text
    assert "tok-siigo" not in connected.text

    shown = client.get("/api/v1/siigo", headers=account["headers"])
    assert shown.status_code == 200
    assert ACCESS_KEY not in shown.text
    assert shown.json()["products"][0]["code"] == "CAM-1"


def test_invoice_needs_a_paid_order_and_is_not_duplicated(client: TestClient, monkeypatch):
    monkeypatch.setattr(siigo_service, "_http", _fake_http)
    CALLS.clear()
    account = _register(client)
    _pay(account["email"], "escala")
    connected = client.post(
        "/api/v1/siigo/connect",
        headers=account["headers"],
        json={"username": USERNAME, "access_key": ACCESS_KEY},
    )
    assert connected.status_code == 200, connected.text

    pending_id = _paid_order(account["email"], status="pending")
    blocked = client.post(
        "/api/v1/siigo/invoices",
        headers=account["headers"],
        json={
            "order_id": pending_id,
            "payment_confirmed": True,
            "authorized": True,
            "identification": "10203040",
            "name": "Laura",
            "last_name": "Gomez",
            "address": "Calle 10 20 30",
            "city_code": "11001",
            "amount_cop": 80000,
        },
    )
    assert blocked.status_code == 400
    assert "pagado" in blocked.json()["detail"]

    order_id = _paid_order(account["email"])
    unattended = client.post(
        "/api/v1/siigo/invoices",
        headers=account["headers"],
        json={
            "order_id": order_id,
            "payment_confirmed": True,
            "identification": "10203040",
            "name": "Laura",
            "last_name": "Gomez",
            "address": "Calle 10 20 30",
            "city_code": "11001",
            "amount_cop": 80000,
        },
    )
    assert unattended.status_code == 400
    assert "persona" in unattended.json()["detail"]
    assert client.get("/api/v1/siigo", headers=account["headers"]).json()["invoices"] == []

    payload = {
        "order_id": order_id,
        "payment_confirmed": True,
        "authorized": True,
        "identification": "10203040",
        "name": "Laura",
        "last_name": "Gomez",
        "address": "Calle 10 20 30",
        "city_code": "11001",
        "phone": "3006003344",
        "amount_cop": 80000,
    }
    created = client.post("/api/v1/siigo/invoices", headers=account["headers"], json=payload)
    assert created.status_code == 201, created.text
    invoice = created.json()
    assert invoice["number"] == "FV-2-25"
    assert invoice["stamp_status"] == "Accepted"
    assert invoice["order_id"] == order_id

    again = client.post("/api/v1/siigo/invoices", headers=account["headers"], json=payload)
    assert again.status_code == 201
    assert again.json()["id"] == invoice["id"]
    assert sum(1 for method, url in CALLS if method == "POST" and url.endswith("/v1/invoices")) == 1

    pdf = client.get(f"/api/v1/siigo/invoices/{invoice['id']}/pdf", headers=account["headers"])
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")
    assert ACCESS_KEY not in pdf.text
