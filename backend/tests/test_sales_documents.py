"""El cotizador y los recibos quedan en Pro. El PDF sale con los datos del negocio."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from tests.conftest import requires_db

pytestmark = requires_db


def _register(client: TestClient) -> dict:
    tag = uuid.uuid4().hex[:8]
    email = f"cotiza-{tag}@test.com"
    response = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"Taller {tag}",
            "owner_name": "Dueña",
            "email": email,
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert response.status_code == 201, response.text
    return {"headers": {"Authorization": f"Bearer {response.json()['access_token']}"}, "email": email}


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
        sub.trial_ends_at = datetime.now(timezone.utc) - timedelta(days=1)
        sub.current_period_end = end
        db.commit()


def test_trial_can_quote_and_pdf_names_the_business(client: TestClient):
    account = _register(client)
    headers = account["headers"]
    created = client.post(
        "/api/v1/sales-documents",
        headers=headers,
        json={
            "client_name": "Laura Gómez",
            "client_phone": "3001234567",
            "valid_days": 8,
            "notes": "Incluye instalación.",
            "items": [{"name": "Mantenimiento", "qty": 2, "unit_price_cop": 80000}],
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["number"].startswith("COT-")
    assert body["total_cop"] == 160000

    listed = client.get("/api/v1/sales-documents", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["allowed"] is True

    pdf = client.get(f"/api/v1/sales-documents/{body['id']}/pdf", headers=headers)
    assert pdf.status_code == 200
    assert pdf.headers["content-type"].startswith("application/pdf")
    assert pdf.content.startswith(b"%PDF")
    assert len(pdf.content) > 500


def test_basico_cannot_create_a_quote(client: TestClient):
    account = _register(client)
    _pay(account["email"], "basico")
    headers = account["headers"]
    listed = client.get("/api/v1/sales-documents", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["allowed"] is False
    assert "plan Pro" in listed.json()["message"]
    created = client.post(
        "/api/v1/sales-documents",
        headers=headers,
        json={
            "client_name": "Laura",
            "items": [{"name": "Corte", "qty": 1, "unit_price_cop": 30000}],
        },
    )
    assert created.status_code == 403
    me = client.get("/api/v1/subscriptions/me", headers=headers)
    assert me.json()["quotes_allowed"] is False


def test_receipt_needs_a_confirmed_paid_order(client: TestClient):
    from app.domain.entities import Order, User
    from app.infrastructure.persistence.database import SessionLocal

    account = _register(client)
    _pay(account["email"], "pro")
    headers = account["headers"]
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == account["email"]).one()
        order = Order(
            tenant_id=user.tenant_id,
            contact_name="Laura",
            contact_phone="3001234567",
            items="Mantenimiento",
            total="$ 160.000",
            customer="Laura Gómez",
            payment="Nequi",
            status="pending",
        )
        db.add(order)
        db.commit()
        order_id = str(order.id)

    blocked = client.post(
        "/api/v1/sales-documents/receipts",
        headers=headers,
        json={"order_id": order_id, "payment_confirmed": True},
    )
    assert blocked.status_code == 422

    with SessionLocal() as db:
        order = db.query(Order).filter(Order.id == uuid.UUID(order_id)).one()
        order.status = "ready"
        db.commit()

    unconfirmed = client.post(
        "/api/v1/sales-documents/receipts",
        headers=headers,
        json={"order_id": order_id, "payment_confirmed": False},
    )
    assert unconfirmed.status_code == 422

    issued = client.post(
        "/api/v1/sales-documents/receipts",
        headers=headers,
        json={"order_id": order_id, "payment_confirmed": True},
    )
    assert issued.status_code == 201, issued.text
    receipt = issued.json()
    assert receipt["kind"] == "receipt"
    assert receipt["number"].startswith("REC-")
    assert receipt["total_cop"] == 160000

    again = client.post(
        "/api/v1/sales-documents/receipts",
        headers=headers,
        json={"order_id": order_id, "payment_confirmed": True},
    )
    assert again.status_code == 201
    assert again.json()["id"] == receipt["id"]

    pdf = client.get(f"/api/v1/sales-documents/{receipt['id']}/pdf", headers=headers)
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")


def test_quote_brand_logo_and_ai_draft(client: TestClient):
    from io import BytesIO

    from PIL import Image

    account = _register(client)
    headers = account["headers"]
    saved = client.put(
        "/api/v1/sales-documents/identity",
        headers=headers,
        json={
            "name": "Taller Norte",
            "tagline": "Desde 2014",
            "nit": "900123456",
            "phone": "6044440000",
            "address": "Calle 10",
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["name"] == "Taller Norte"
    assert body["tagline"] == "Desde 2014"
    assert "logo_path" not in body

    image = Image.new("RGB", (40, 40), (20, 40, 80))
    raw = BytesIO()
    image.save(raw, format="PNG")
    uploaded = client.post(
        "/api/v1/sales-documents/logo",
        headers=headers,
        files={"file": ("logo.png", raw.getvalue(), "image/png")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["logo"] == "/api/v1/sales-documents/logo"
    logo = client.get("/api/v1/sales-documents/logo", headers=headers)
    assert logo.status_code == 200
    assert logo.content.startswith(b"\x89PNG")

    listed = client.get("/api/v1/sales-documents", headers=headers)
    assert listed.json()["business"]["name"] == "Taller Norte"
    assert "logo_path" not in listed.json()["business"]

    draft = client.post(
        "/api/v1/sales-documents/assist",
        headers=headers,
        json={"text": "Para Laura, 2 mantenimientos a 80.000"},
    )
    assert draft.status_code == 200, draft.text
    assert draft.json()["client_name"] == "Laura"
    assert draft.json()["items"][0]["qty"] == 2
    assert draft.json()["items"][0]["unit_price_cop"] == 80000

    missing = client.post(
        "/api/v1/sales-documents/assist",
        headers=headers,
        json={"text": "cotiza un mantenimiento"},
    )
    assert missing.status_code == 422

    created = client.post(
        "/api/v1/sales-documents",
        headers=headers,
        json={
            "client_name": "Laura",
            "items": [{"name": "Mantenimiento", "qty": 2, "unit_price_cop": 80000}],
        },
    )
    assert created.status_code == 201, created.text
    pdf = client.get(f"/api/v1/sales-documents/{created.json()['id']}/pdf", headers=headers)
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")

    removed = client.delete("/api/v1/sales-documents/logo", headers=headers)
    assert removed.status_code == 200
    assert removed.json()["logo"] == ""


def test_chat_ai_does_not_send_quote_pdfs():
    from app.application.ai.ai_conversation_service import SALES_PLAYBOOK, _commerce_tools
    from app.application.sales.quote_tools import run_quote_tool

    names = [((tool.get("function") or {}).get("name")) for tool in _commerce_tools(None)]
    assert "crear_cotizacion" not in names
    assert "No envíes cotizaciones en PDF" in SALES_PLAYBOOK
    refused = run_quote_tool(uuid.uuid4(), "crear_cotizacion", {"client_name": "Laura", "items": []})
    assert "cotizador" in refused
    assert "enviada" not in refused


def test_basico_cannot_ask_the_ai_for_a_quote(client: TestClient):
    account = _register(client)
    _pay(account["email"], "basico")
    blocked = client.post(
        "/api/v1/sales-documents/assist",
        headers=account["headers"],
        json={"text": "Para Laura, 1 corte a 30.000"},
    )
    assert blocked.status_code == 403
