"""El negocio arma su cotizador, pide los datos de la empresa y guarda lo que el cliente mandó."""
from __future__ import annotations

import base64
import uuid

from fastapi.testclient import TestClient

from tests.conftest import requires_db
from tests.test_sales_documents import _pay, _register

pytestmark = requires_db

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def test_owner_saves_a_legal_entity_quote_with_chat_files(client: TestClient):
    from app.application.messaging.media_cache import save_media_from_webhook
    from app.domain.entities import Conversation, Message, User
    from app.domain.entities.enums import MessageDirection, MessageSource, MessageStatus
    from app.infrastructure.persistence.database import SessionLocal

    account = _register(client)
    headers = account["headers"]
    listed = client.get("/api/v1/sales-documents", headers=headers)
    assert listed.status_code == 200
    profiles = listed.json()["profiles"]
    names = [profile["name"] for profile in profiles]
    assert "Precio de lista" in names
    legal = next(profile for profile in profiles if profile["name"] == "Persona jurídica")

    missing = client.post(
        "/api/v1/sales-documents",
        headers=headers,
        json={
            "profile_id": legal["id"],
            "client_fields": {"razon_social": "Eventos del Norte SAS"},
            "items": [{"name": "Montaje", "qty": 1, "unit_price_cop": 450000}],
        },
    )
    assert missing.status_code == 422
    assert "NIT" in missing.json()["detail"]

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == account["email"]).one()
        chat = Conversation(
            tenant_id=user.tenant_id,
            contact_phone="3005550199",
            contact_name="Laura Gómez",
        )
        db.add(chat)
        db.flush()
        evo_id = f"rut-{uuid.uuid4().hex[:10]}"
        message = Message(
            tenant_id=user.tenant_id,
            conversation_id=chat.id,
            direction=MessageDirection.IN.value,
            source=MessageSource.CONTACT.value,
            body="[document]\nRUT Eventos del Norte.pdf",
            status=MessageStatus.RECEIVED.value,
            evolution_message_id=evo_id,
        )
        db.add(message)
        db.commit()
        chat_id = str(chat.id)
        message_id = str(message.id)
        tenant_id = str(user.tenant_id)

    save_media_from_webhook(tenant_id, evo_id, base64.b64encode(PDF).decode(), "document", "application/pdf")

    materials = client.get(f"/api/v1/sales-documents/chats/{chat_id}/materials", headers=headers)
    assert materials.status_code == 200, materials.text
    assert materials.json()["files"][0]["label"] == "RUT"
    assert materials.json()["suggested"]["nombre"] == "Laura Gómez"

    camera = client.post(
        "/api/v1/sales-documents/files",
        headers=headers,
        files={"file": ("camara.pdf", PDF, "application/pdf")},
    )
    assert camera.status_code == 200, camera.text

    created = client.post(
        "/api/v1/sales-documents",
        headers=headers,
        json={
            "profile_id": legal["id"],
            "conversation_id": chat_id,
            "client_fields": {
                "razon_social": "Eventos del Norte SAS",
                "nit": "901555444-1",
                "contacto": "Laura Gómez",
            },
            "attachments": [
                {"message_id": message_id, "label": "RUT"},
                {"file_id": camera.json()["file_id"], "label": "Cámara de comercio"},
            ],
            "items": [{"name": "Montaje", "qty": 1, "unit_price_cop": 450000}],
            "notes": "Incluye personal técnico.",
        },
    )
    assert created.status_code == 201, created.text
    quote = created.json()
    assert quote["client_name"] == "Eventos del Norte SAS"
    assert quote["client_fields"]["nit"] == "901555444-1"
    assert [item["label"] for item in quote["attachments"]] == ["RUT", "Cámara de comercio"]

    saved = client.get(
        f"/api/v1/sales-documents/{quote['id']}/files/{quote['attachments'][0]['id']}",
        headers=headers,
    )
    assert saved.status_code == 200
    assert saved.content.startswith(b"%PDF")

    pdf = client.get(f"/api/v1/sales-documents/{quote['id']}/pdf", headers=headers)
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")
    assert len(pdf.content) > 500
    assert any(line["label"] == "NIT" and line["value"] == "901555444-1" for line in quote["field_lines"])

    table = client.post(
        "/api/v1/sales-documents/profiles",
        headers=headers,
        json={
            "name": "Tabla de eventos",
            "pricing": "table",
            "use_chat": False,
            "notes": "Anticipo del 50%.",
            "fields": [{"label": "Nombre del cliente", "kind": "text", "required": True}],
            "price_lines": [{"name": "Hora de sonido", "unit_price_cop": 180000}],
        },
    )
    assert table.status_code == 201, table.text
    assert table.json()["price_lines"][0]["unit_price_cop"] == 180000

    removed = client.delete(f"/api/v1/sales-documents/{quote['id']}", headers=headers)
    assert removed.status_code == 200


def test_photo_of_a_price_table_becomes_a_quote_draft(client: TestClient, monkeypatch):
    account = _register(client)
    monkeypatch.setattr(
        "app.application.sales.quote_from_photo.gemini_client.is_configured",
        lambda: True,
    )
    monkeypatch.setattr(
        "app.application.sales.quote_from_photo.gemini_client.read_quote_table",
        lambda *_a, **_k: (
            '{"name":"Oficinas","notes":"Plazo 12 meses. Área 13,16 m².",'
            '"price_lines":['
            '{"name":"Oficina mes 1 con IVA","unit_price_cop":"2.303.813"},'
            '{"name":"Oficina mes 3 al 12 con IVA","unit_price_cop":3890885},'
            '{"name":"Descuento","unit_price_cop":50}'
            "]}"
        ),
    )
    photo = b"\xff\xd8\xff" + b"tabla"
    drafted = client.post(
        "/api/v1/sales-documents/profiles/from-photo",
        headers=account["headers"],
        files={"file": ("tabla.jpg", photo, "image/jpeg")},
    )
    assert drafted.status_code == 200, drafted.text
    body = drafted.json()
    assert body["pricing"] == "table"
    assert body["name"] == "Oficinas"
    assert [line["unit_price_cop"] for line in body["price_lines"]] == [2303813, 3890885, 50]
    assert "12 meses" in body["notes"]

    empty = client.post(
        "/api/v1/sales-documents/profiles/from-photo",
        headers=account["headers"],
        files={"file": ("tabla.jpg", b"no-es-imagen", "image/jpeg")},
    )
    assert empty.status_code == 422


def _xlsx(rows: list[list]) -> bytes:
    import io
    import zipfile

    shared: list[str] = []
    sheet_rows = []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{chr(65 + c)}{r}"
            if isinstance(value, str):
                if value not in shared:
                    shared.append(value)
                cells.append(f'<c r="{ref}" t="s"><v>{shared.index(value)}</v></c>')
            elif value is not None:
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
        sheet_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml", f"<sst {ns}>" + "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {ns}><sheetData>{''.join(sheet_rows)}</sheetData></worksheet>")
    return buf.getvalue()


def test_excel_price_table_becomes_a_quote_draft(client: TestClient):
    account = _register(client)
    book = _xlsx([
        ["Producto", "Precio"],
        ["Oficina mes 1", 2303813],
        ["Oficina mes 3", "3.890.885"],
        ["Sin precio", ""],
    ])
    drafted = client.post(
        "/api/v1/sales-documents/profiles/from-sheet",
        headers=account["headers"],
        files={"file": ("Oficinas.xlsx", book, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert drafted.status_code == 200, drafted.text
    body = drafted.json()
    assert body["pricing"] == "table"
    assert body["name"] == "Oficinas"
    assert [line["name"] for line in body["price_lines"]] == ["Oficina mes 1", "Oficina mes 3"]
    assert [line["unit_price_cop"] for line in body["price_lines"]] == [2303813, 3890885]

    broken = client.post(
        "/api/v1/sales-documents/profiles/from-sheet",
        headers=account["headers"],
        files={"file": ("Oficinas.xlsx", b"no-es-excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert broken.status_code == 422

    old = client.post(
        "/api/v1/sales-documents/profiles/from-sheet",
        headers=account["headers"],
        files={"file": ("Oficinas.xls", book, "application/vnd.ms-excel")},
    )
    assert old.status_code == 422


def test_basico_cannot_read_a_quote_sheet(client: TestClient):
    account = _register(client)
    _pay(account["email"], "basico")
    blocked = client.post(
        "/api/v1/sales-documents/profiles/from-sheet",
        headers=account["headers"],
        files={"file": ("tabla.xlsx", _xlsx([["Producto", "Precio"], ["Hora", 80000]]), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert blocked.status_code == 403


def test_basico_cannot_read_a_quote_photo(client: TestClient):
    account = _register(client)
    _pay(account["email"], "basico")
    blocked = client.post(
        "/api/v1/sales-documents/profiles/from-photo",
        headers=account["headers"],
        files={"file": ("tabla.jpg", b"\xff\xd8\xfftabla", "image/jpeg")},
    )
    assert blocked.status_code == 403


def test_basico_cannot_save_a_quote_profile(client: TestClient):
    account = _register(client)
    _pay(account["email"], "basico")
    blocked = client.post(
        "/api/v1/sales-documents/profiles",
        headers=account["headers"],
        json={
            "name": "Tabla",
            "pricing": "inventory",
            "fields": [{"label": "Nombre", "kind": "text", "required": True}],
        },
    )
    assert blocked.status_code == 403
