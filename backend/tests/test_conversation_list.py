"""La lista de chats ordena por el último mensaje y trae su vista previa."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.domain.entities import Conversation, Message, WhatsAppSession
from app.domain.entities.enums import MessageDirection, MessageSource, MessageStatus
from tests.conftest import requires_db
from tests.test_phase1 import _register


@requires_db
def test_conversation_list_orders_by_last_message_and_shows_preview(client: TestClient):
    auth = _register(client)
    headers = {"Authorization": f"Bearer {auth['access_token']}"}
    tenant_id = uuid.UUID(auth["tenant_id"])
    connection_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        session = db.query(WhatsAppSession).filter(WhatsAppSession.tenant_id == tenant_id).one_or_none()
        if session is None:
            session = WhatsAppSession(
                tenant_id=tenant_id,
                instance_name=f"test-{tenant_id.hex[:12]}",
            )
            db.add(session)
            db.flush()
        session.active_connection_id = connection_id
        older = Conversation(
            tenant_id=tenant_id,
            whatsapp_connection_id=connection_id,
            contact_phone="+573001110001",
            contact_name="Ana",
            last_message_at=now - timedelta(hours=2),
        )
        newer = Conversation(
            tenant_id=tenant_id,
            whatsapp_connection_id=connection_id,
            contact_phone="+573001110002",
            contact_name="Luis",
            # La columna quedó atrás a propósito: el orden debe salir del mensaje real.
            last_message_at=now - timedelta(days=1),
        )
        db.add_all([older, newer])
        db.flush()
        db.add_all(
            [
                Message(
                    tenant_id=tenant_id,
                    conversation_id=older.id,
                    direction=MessageDirection.IN.value,
                    source=MessageSource.CONTACT.value,
                    body="mensaje viejo",
                    status=MessageStatus.RECEIVED.value,
                    created_at=now - timedelta(hours=2),
                ),
                Message(
                    tenant_id=tenant_id,
                    conversation_id=newer.id,
                    direction=MessageDirection.IN.value,
                    source=MessageSource.CONTACT.value,
                    body="mensaje reciente " + ("x" * 120),
                    status=MessageStatus.RECEIVED.value,
                    created_at=now - timedelta(minutes=5),
                ),
            ]
        )
        db.commit()
        newer_id = str(newer.id)
        older_id = str(older.id)

    response = client.get("/api/v1/conversations?archived=false", headers=headers)
    assert response.status_code == 200, response.text
    rows = response.json()
    ids = [row["id"] for row in rows]
    assert ids.index(newer_id) < ids.index(older_id)
    by_id = {row["id"]: row for row in rows}
    assert by_id[newer_id]["last_message_preview"].startswith("mensaje reciente")
    assert len(by_id[newer_id]["last_message_preview"]) <= 80
    assert by_id[older_id]["last_message_preview"] == "mensaje viejo"
