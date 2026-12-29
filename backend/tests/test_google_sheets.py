"""Los pedidos pagados quedan en una hoja de Google del negocio. La factura la emite una persona."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.application.integrations import google_sheets_service as sheets
from tests.conftest import requires_db
from tests.test_phase1 import _register


def _order(**overrides):
    data = dict(
        id=uuid.uuid4(),
        created_at=datetime(2026, 12, 29, 3, 30, tzinfo=timezone.utc),
        invoice_name="Laura Gómez",
        customer="Laura",
        contact_name="Laura",
        contact_phone="+573001112233",
        invoice_id_type="13",
        invoice_number="1020304",
        invoice_email="laura@correo.test",
        items="2 camisetas",
        total="$80.000",
        payment="Nequi",
        delivery="Calle 10 #20-30, Medellín",
        tracking="",
        status="ready",
        invoice_done=False,
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def test_sheets_scope_only_opens_the_file_omitel_creates(monkeypatch):
    monkeypatch.setattr(sheets, "sheets_available", lambda: True)
    monkeypatch.setattr(sheets.settings, "google_client_id", "cliente-de-prueba")
    url = sheets.start_sheets_connect(tenant_id=uuid.uuid4(), user_id=uuid.uuid4())
    assert "drive.file" in url
    assert "spreadsheets" not in url
    assert "drive.readonly" not in url
    assert "access_type=offline" in url
    state = url.split("state=")[1].split("&")[0]
    assert state.startswith("gsheet_")
    assert sheets.pop_sheets_state(state) is not None
    assert sheets.pop_sheets_state(state) is None
    assert sheets.pop_sheets_state("gcal_other") is None


def test_order_row_is_ready_to_copy_into_any_invoicing_program():
    row = sheets.order_row(_order())
    assert row == [
        row[0],
        "2026-12-28",
        "Laura Gómez",
        "+573001112233",
        "Cédula",
        "1020304",
        "laura@correo.test",
        "2 camisetas",
        "$80.000",
        "Nequi",
        "Calle 10 #20-30, Medellín",
        "",
        "Pagado, listo para facturar",
        "No",
    ]
    assert sheets.HEADERS[3] == "Teléfono"
    assert sheets.LAST_COL == "N"
    assert len(row) == len(sheets.HEADERS)


def test_nit_dispatched_and_cancelled_rows_keep_the_billing_state():
    nit = sheets.order_row(_order(invoice_id_type="31", invoice_number="900123456", invoice_done=True, status="dispatched", tracking="SERVI-99"))
    assert nit[4] == "NIT"
    assert nit[11] == "SERVI-99"
    assert nit[12] == "Despachado"
    assert nit[13] == "Sí"
    cancelled = sheets.order_row(_order(status="cancelled", invoice_number="", invoice_id_type=""))
    assert cancelled[4] == ""
    assert cancelled[12] == "Cancelado"


def test_sheet_date_uses_bogota_not_utc():
    late = datetime(2026, 12, 29, 3, 30, tzinfo=timezone.utc)
    assert sheets._sheet_date(late) == "2026-12-28"
    local = datetime(2026, 12, 29, 8, 0, tzinfo=ZoneInfo("America/Bogota"))
    assert sheets._sheet_date(local) == "2026-12-29"
    assert sheets._sheet_date(None) == ""


def test_pending_order_is_not_written(monkeypatch):
    called = {"n": 0}

    def boom(*_args, **_kwargs):
        called["n"] += 1
        raise AssertionError("no debía hablar con Google")

    monkeypatch.setattr(sheets, "_access_token", boom)
    tenant = SimpleNamespace(id=uuid.uuid4(), profile=SimpleNamespace(google_sheets_refresh_token="x"))
    order = _order(status="pending")
    assert sheets.sync_order_sheet(SimpleNamespace(), tenant, order) is False
    assert called["n"] == 0


def test_existing_row_is_updated_instead_of_duplicated(monkeypatch):
    order = _order()
    calls: list[tuple] = []

    def fake_http(method, url, *, access, json=None, params=None):
        calls.append((method, url, json))
        if method == "GET" and url.endswith(sheets._range("A:A")):
            return {"values": [["Pedido"], [str(order.id)]]}
        return {}

    monkeypatch.setattr(sheets, "_http", fake_http)
    sheets._upsert_row("token", "hoja-omitel", order)
    assert any(method == "PUT" and "A2" in url and f"{sheets.LAST_COL}2" in url for method, url, _body in calls)
    assert not any(":append" in url for _method, url, _body in calls)


def test_old_headers_are_rewritten_when_the_columns_change(monkeypatch):
    writes: list[list[str]] = []

    def fake_http(method, url, *, access, json=None, params=None):
        if method == "GET":
            return {"values": [["Pedido", "Fecha", "Cliente"]]}
        writes.append((json or {}).get("values", [[]])[0])
        return {}

    monkeypatch.setattr(sheets, "_http", fake_http)
    assert sheets._ensure_headers("token", "hoja-omitel") is True
    assert writes == [sheets.HEADERS]


def test_matching_headers_are_left_alone(monkeypatch):
    writes = []

    def fake_http(method, url, *, access, json=None, params=None):
        if method == "GET":
            return {"values": [sheets.HEADERS]}
        writes.append(url)
        return {}

    monkeypatch.setattr(sheets, "_http", fake_http)
    assert sheets._ensure_headers("token", "hoja-omitel") is False
    assert writes == []


def test_new_row_is_appended_when_the_order_is_not_on_the_sheet(monkeypatch):
    order = _order()
    calls: list[tuple] = []

    def fake_http(method, url, *, access, json=None, params=None):
        calls.append((method, url, json, params))
        if method == "GET":
            return {"values": [["Pedido"]]}
        return {}

    monkeypatch.setattr(sheets, "_http", fake_http)
    sheets._upsert_row("token", "hoja-omitel", order)
    appends = [item for item in calls if ":append" in item[1]]
    assert len(appends) == 1
    assert appends[0][2]["values"][0][0] == str(order.id)
    assert appends[0][3]["insertDataOption"] == "INSERT_ROWS"


def test_format_freezes_the_header_and_sets_readable_columns(monkeypatch):
    payloads = []

    def fake_http(method, url, *, access, json=None, params=None):
        payloads.append(json)
        return {}

    monkeypatch.setattr(sheets, "_http", fake_http)
    sheets._format_sheet("token", "hoja-omitel", {"sheets": [{"properties": {"sheetId": 7}}]})
    requests = payloads[0]["requests"]
    assert requests[0]["updateSheetProperties"]["properties"]["gridProperties"]["frozenRowCount"] == 1
    assert requests[1]["repeatCell"]["cell"]["userEnteredFormat"]["textFormat"]["bold"] is True
    widths = [item["updateDimensionProperties"]["properties"]["pixelSize"] for item in requests[2:]]
    assert widths == list(sheets.COLUMN_WIDTHS)
    assert len(widths) == len(sheets.HEADERS)


def test_format_failure_does_not_raise(monkeypatch):
    def fail_http(*_args, **_kwargs):
        raise sheets.SheetsError("Google no pudo actualizar la hoja.")

    monkeypatch.setattr(sheets, "_http", fail_http)
    sheets._format_sheet("token", "hoja-omitel")


def test_google_failure_keeps_the_last_error_and_does_not_raise(monkeypatch):
    profile = SimpleNamespace(
        google_sheets_refresh_token="encrypted",
        google_sheets_last_error=None,
        google_sheets_synced_at=None,
        tenant_id=uuid.uuid4(),
    )
    tenant = SimpleNamespace(id=profile.tenant_id, profile=profile)

    monkeypatch.setattr(sheets, "decrypt", lambda _value: "refresh")
    monkeypatch.setattr(sheets, "_access_token", lambda *_args, **_kwargs: "token")
    monkeypatch.setattr(sheets, "_ensure_sheet", lambda *_args, **_kwargs: (_ for _ in ()).throw(sheets.SheetsError("Google no pudo actualizar la hoja.")))

    assert sheets.sync_order_sheet(SimpleNamespace(), tenant, _order()) is False
    assert profile.google_sheets_last_error == "Google no pudo actualizar la hoja."
    assert profile.google_sheets_synced_at is None


@requires_db
def test_oauth_cancel_returns_to_the_sheet_pane(client: TestClient):
    response = client.get(
        "/api/v1/auth/google/callback",
        params={"state": "gsheet_expired", "error": "access_denied"},
        follow_redirects=False,
    )
    assert response.status_code in (302, 307)
    location = response.headers["location"]
    assert "sheets=error" in location
    assert "Cancelaste" in location


@requires_db
def test_paid_order_lands_on_the_sheet_and_a_google_failure_does_not_lose_it(client: TestClient, monkeypatch):
    from app.application.ai.ai_shortcut_service import OrderSummary
    from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
    from app.application.orders.order_service import record_ai_order
    from app.domain.entities import Conversation, Tenant, WhatsAppSession
    from app.domain.entities.enums import WhatsAppStatus
    from app.infrastructure.persistence.database import SessionLocal
    from app.shared.core.secret_box import encrypt

    auth = _register(client)
    headers = {"Authorization": f"Bearer {auth['access_token']}"}
    tenant_id = uuid.UUID(client.get("/api/v1/tenants/me", headers=headers).json()["id"])

    status = client.get("/api/v1/orders/sheets", headers=headers)
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["connected"] is False
    assert body["pending"] == 0
    assert "url" in body

    missing = client.post("/api/v1/orders/sheets/sync", headers=headers)
    assert missing.status_code == 400
    assert "conecta" in missing.json()["detail"].lower()

    started = client.post("/api/v1/orders/sheets/connect", headers=headers)
    if started.status_code == 400:
        assert "Google" in started.json()["detail"]
    else:
        assert started.status_code == 200, started.text
        assert "drive.file" in started.json()["url"]
        assert "gsheet_" in started.json()["url"]

    from app.domain.entities import User
    from app.domain.entities.enums import UserRole
    from app.infrastructure.persistence.database import SessionLocal
    from app.shared.core.security import hash_password

    agent_email = f"agente-{uuid.uuid4().hex[:8]}@example.com"
    with SessionLocal() as db:
        db.add(
            User(
                tenant_id=tenant_id,
                email=agent_email,
                full_name="Dayana",
                hashed_password=hash_password("AgentPass123", email=agent_email),
                role=UserRole.AGENT.value,
            )
        )
        db.commit()
    login = client.post("/api/v1/auth/login", json={"email": agent_email, "password": "AgentPass123"})
    assert login.status_code == 200, login.text
    agent = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.post("/api/v1/orders/sheets/connect", headers=agent).status_code == 403
    assert client.post("/api/v1/orders/sheets/sync", headers=agent).status_code == 403
    assert client.delete("/api/v1/orders/sheets", headers=agent).status_code == 403
    assert client.get("/api/v1/orders/sheets", headers=agent).status_code == 200

    calls: list[tuple] = []

    def fake_http(method, url, *, access, json=None, params=None):
        calls.append((method, url, json))
        if method == "POST" and url.rstrip("/").endswith("/spreadsheets"):
            return {"spreadsheetId": "hoja-omitel", "sheets": [{"properties": {"sheetId": 0}}]}
        if method == "GET" and url.endswith("/values/" + sheets._range(f"A1:{sheets.LAST_COL}1")):
            return {"values": [sheets.HEADERS]}
        if method == "GET" and "/values/" in url and url.endswith(sheets._range("A:A")):
            return {"values": [["Pedido"]]}
        return {}

    monkeypatch.setattr(sheets, "_http", fake_http)
    monkeypatch.setattr(sheets, "_access_token", lambda db, tenant: "token")

    with SessionLocal() as db:
        tenant = db.get(Tenant, tenant_id)
        tenant.whatsapp_status = WhatsAppStatus.CONNECTED.value
        db.add(
            WhatsAppSession(
                tenant_id=tenant.id,
                instance_name=f"inst_{uuid.uuid4().hex[:8]}",
                status=WhatsAppStatus.CONNECTED.value,
            )
        )
        chat = Conversation(
            tenant_id=tenant.id,
            contact_phone=f"+57300{uuid.uuid4().int % 10_000_000:07d}",
            contact_name="Laura",
            last_message_at=datetime.now(timezone.utc),
        )
        db.add(chat)
        db.flush()
        profile = get_or_create_tenant_profile(db, tenant_id)
        profile.google_sheets_refresh_token = encrypt("refresh")
        profile.google_sheets_email = "dueno@gmail.com"
        db.commit()
        pending = record_ai_order(
            db,
            tenant,
            chat,
            OrderSummary(
                items="1 gorra",
                total="$20.000",
                customer="Laura Gómez",
                delivery="Calle 10",
                payment="Nequi",
                paid=False,
            ),
        )
        assert sheets.sync_order_sheet(db, tenant, pending) is False
        chat2 = Conversation(
            tenant_id=tenant.id,
            contact_phone=f"+57301{uuid.uuid4().int % 10_000_000:07d}",
            contact_name="Mario",
            last_message_at=datetime.now(timezone.utc),
        )
        db.add(chat2)
        db.flush()
        order = record_ai_order(
            db,
            tenant,
            chat2,
            OrderSummary(
                items="2 camisetas",
                total="$80.000",
                customer="Laura Gómez",
                delivery="Calle 10",
                payment="Nequi",
                paid=True,
                invoice_name="Laura Gómez",
                invoice_number="1020304",
                invoice_id_type="13",
            ),
        )
        order_id = str(order.id)
        db.commit()
        assert sheets.sync_order_sheet(db, tenant, order) is True
        db.commit()

    assert any(method == "POST" and url.rstrip("/").endswith("/spreadsheets") for method, url, _body in calls)
    assert any(":append" in url for _method, url, _body in calls)
    assert any(url.endswith(":batchUpdate") for _method, url, _body in calls)

    shown = client.get("/api/v1/orders/sheets", headers=headers).json()
    assert shown["connected"] is True
    assert shown["email"] == "dueno@gmail.com"
    assert "hoja-omitel" in shown["url"]
    assert shown["pending"] == 1
    assert shown["synced_at"]

    sent = client.patch(
        f"/api/v1/orders/{order_id}",
        headers=headers,
        json={"status": "dispatched", "tracking": "SERVI-99", "notify_customer": False},
    )
    assert sent.status_code == 200, sent.text
    still_open = client.get("/api/v1/orders/sheets", headers=headers).json()
    assert still_open["pending"] == 1

    synced = client.post("/api/v1/orders/sheets/sync", headers=headers)
    assert synced.status_code == 200, synced.text
    assert synced.json()["wrote"] >= 1

    def fail_http(*_args, **_kwargs):
        raise sheets.SheetsError("Google no pudo actualizar la hoja.")

    monkeypatch.setattr(sheets, "_http", fail_http)
    marked = client.patch(
        f"/api/v1/orders/{order_id}/invoice",
        headers=headers,
        json={"invoice_name": "Laura Gómez", "invoice_number": "1020304", "invoice_done": True},
    )
    assert marked.status_code == 200, marked.text
    assert marked.json()["invoice_done"] is True
    after_fail = client.get("/api/v1/orders/sheets", headers=headers).json()
    assert after_fail["connected"] is True
    assert after_fail["last_error"]
    assert after_fail["pending"] == 0

    other = {"Authorization": f"Bearer {_register(client)['access_token']}"}
    assert client.delete("/api/v1/orders/sheets", headers=other).status_code == 200
    still = client.get("/api/v1/orders/sheets", headers=headers).json()
    assert still["connected"] is True

    gone = client.delete("/api/v1/orders/sheets", headers=headers)
    assert gone.status_code == 200, gone.text
    assert gone.json()["connected"] is False
    assert gone.json()["url"] == ""
