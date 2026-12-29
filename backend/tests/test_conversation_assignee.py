from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from tests.conftest import requires_db
from tests.test_phase1 import _register


def _enable_chat_assignees(tenant_id: uuid.UUID) -> None:
    from app.domain.entities import Tenant
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        tenant = db.get(Tenant, tenant_id)
        assert tenant is not None
        overrides = dict(tenant.platform_overrides or {})
        features = dict(overrides.get("features") or {})
        features["chat_assignees"] = True
        overrides["features"] = features
        # Estas pruebas invitan a dos asesoras. El tope de Básico es 2 usuarios contando al dueño.
        limits = dict(overrides.get("limits") or {})
        limits["max_team_members"] = 5
        overrides["limits"] = limits
        tenant.platform_overrides = overrides
        db.commit()


def _conversation(tenant_id: uuid.UUID) -> uuid.UUID:
    from app.domain.entities import Conversation
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        conversation = Conversation(
            tenant_id=tenant_id,
            contact_phone=f"+57300{uuid.uuid4().int % 10_000_000:07d}",
            contact_name="Cliente",
            whatsapp_connection_id=uuid.uuid4(),
            ai_active=True,
        )
        db.add(conversation)
        db.commit()
        return conversation.id


def _invite_agent(client: TestClient, owner_headers: dict, *, name: str, color: str) -> dict:
    email = f"{name.lower()}-{uuid.uuid4().hex[:8]}@example.com"
    password = "AgentPass123"
    resp = client.post(
        "/api/v1/users",
        json={
            "email": email,
            "full_name": name,
            "password": password,
            "role": "agent",
            "color": color,
        },
        headers=owner_headers,
    )
    assert resp.status_code == 201, resp.text
    login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return {
        "id": resp.json()["id"],
        "headers": {"Authorization": f"Bearer {token}"},
        "email": email,
        "color": resp.json().get("color"),
    }


@requires_db
def test_assignee_is_sticky_nobody_can_reassign(client: TestClient):
    auth = _register(client)
    owner_headers = {"Authorization": f"Bearer {auth['access_token']}"}
    tenant_id = uuid.UUID(auth["tenant_id"])
    _enable_chat_assignees(tenant_id)
    conversation_id = _conversation(tenant_id)
    base = f"/api/v1/conversations/{conversation_id}/assignee"

    dayana = _invite_agent(client, owner_headers, name="Dayana", color="#E91E63")
    milena = _invite_agent(client, owner_headers, name="Milena", color="#1E88E5")

    claimed = client.patch(base, json={"user_id": dayana["id"]}, headers=dayana["headers"])
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["assigned_user_id"] == dayana["id"]
    assert claimed.json()["assignee_name"] == "Dayana"
    assert claimed.json()["assignee_color"] == "#E91E63"
    # Al marcar el chat, la IA se pausa sola (modo manual) para no cruzarse con la asesora.
    assert claimed.json()["mode"] == "manual"
    assert claimed.json()["ai_active"] is False

    steal = client.patch(base, json={"user_id": milena["id"]}, headers=milena["headers"])
    assert steal.status_code == 403

    clear = client.patch(base, json={"user_id": None}, headers=milena["headers"])
    assert clear.status_code == 403

    check = client.patch(base, json={"user_id": dayana["id"]}, headers=dayana["headers"])
    assert check.status_code == 200
    assert check.json()["assigned_user_id"] == dayana["id"]

    # Ni el dueño puede reasignar ni liberar: la marca es fija una vez puesta.
    owner_reassign = client.patch(base, json={"user_id": milena["id"]}, headers=owner_headers)
    assert owner_reassign.status_code == 403

    owner_clear = client.patch(base, json={"user_id": None}, headers=owner_headers)
    assert owner_clear.status_code == 403

    still = client.patch(base, json={"user_id": dayana["id"]}, headers=dayana["headers"])
    assert still.status_code == 200
    assert still.json()["assigned_user_id"] == dayana["id"]
    assert still.json()["assignee_name"] == "Dayana"


@requires_db
def test_assignee_mark_is_soft_other_agent_can_still_edit_chat(client: TestClient):
    """La marca no bloquea que la otra asesora siga trabajando el chat (solo no quita el nombre)."""
    auth = _register(client)
    owner_headers = {"Authorization": f"Bearer {auth['access_token']}"}
    tenant_id = uuid.UUID(auth["tenant_id"])
    _enable_chat_assignees(tenant_id)
    conversation_id = _conversation(tenant_id)

    dayana = _invite_agent(client, owner_headers, name="Dayana", color="#E91E63")
    milena = _invite_agent(client, owner_headers, name="Milena", color="#1E88E5")
    assert (
        client.patch(
            f"/api/v1/conversations/{conversation_id}/assignee",
            json={"user_id": dayana["id"]},
            headers=dayana["headers"],
        ).status_code
        == 200
    )

    notes = client.patch(
        f"/api/v1/conversations/{conversation_id}/notes",
        json={"client_notes": "Le interesa la A2C"},
        headers=milena["headers"],
    )
    assert notes.status_code == 200, notes.text
    assert "A2C" in (notes.json().get("client_notes") or "")
    assert notes.json()["assigned_user_id"] == dayana["id"]
