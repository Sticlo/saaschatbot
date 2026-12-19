"""Convivencia WhatsApp Business + Cloud API: alta, sync y webhooks sin red."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx

from app.application.messaging import meta_webhook_processor as processor
from app.application.whatsapp import meta_cloud_service as cloud
from app.domain.entities.enums import WhatsAppStatus
from app.infrastructure.meta.cloud_api_client import MetaCloudAPIClient
from app.presentation.schemas.whatsapp import WhatsAppEmbeddedSignupCompleteRequest


def test_complete_accepts_waba_without_phone_number():
    body = WhatsAppEmbeddedSignupCompleteRequest(
        code="code-1234",
        waba_id="998877",
        coexistence=True,
    )
    assert body.phone_number_id is None
    assert body.coexistence is True


def test_resolve_phone_uses_the_only_number_on_the_waba(monkeypatch):
    monkeypatch.setattr(
        cloud.meta_cloud_client,
        "list_waba_phone_numbers",
        lambda **kwargs: [{"id": "1555", "display_phone_number": "+57 300 111 2233"}],
    )
    phone_id = cloud.resolve_embedded_phone_number_id(waba_id="998877", access_token="tok")
    assert phone_id == "1555"


def test_coexistence_skips_phone_register(monkeypatch):
    called = {"register": False}

    def boom(**kwargs):
        called["register"] = True
        raise AssertionError("no debe registrar un número que sigue en WhatsApp Business")

    monkeypatch.setattr(cloud.meta_cloud_client, "get_phone_number", boom)
    monkeypatch.setattr(cloud.meta_cloud_client, "register_phone_number", boom)
    session = SimpleNamespace(meta_phone_number_id="1555", metadata_json={})
    cloud.ensure_cloud_api_phone_registered(session, access_token="tok", coexistence=True)
    assert called["register"] is False


def test_coexistence_sync_asks_contacts_then_history(monkeypatch):
    calls = []

    def fake_sync(**kwargs):
        calls.append(kwargs["sync_type"])
        return {"request_id": f"req-{kwargs['sync_type']}"}

    monkeypatch.setattr(cloud.meta_cloud_client, "request_smb_app_sync", fake_sync)
    session = SimpleNamespace(meta_phone_number_id="1555", metadata_json={})
    cloud.start_coexistence_sync(session, access_token="tok")
    assert calls == ["smb_app_state_sync", "history"]
    assert session.metadata_json["coexistence_contacts_sync"] == "req-smb_app_state_sync"
    assert session.metadata_json["coexistence_history_sync"] == "req-history"


def test_subscribe_coexistence_includes_business_app_fields(monkeypatch):
    monkeypatch.setattr("app.infrastructure.meta.cloud_api_client.settings.meta_graph_api_version", "v21.0")

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode()
        assert "subscribed_fields=" in body
        assert "history" in body
        assert "smb_app_state_sync" in body
        assert "smb_message_echoes" in body
        assert "account_update" in body
        return httpx.Response(200, json={"success": True})

    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        return real_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.infrastructure.meta.cloud_api_client.httpx.Client", fake_client)
    out = MetaCloudAPIClient().subscribe_waba_to_app(
        waba_id="998877",
        access_token="tok",
        coexistence=True,
    )
    assert out["success"] is True


class _FakeDB:
    def __init__(self, tenant, conversations=None):
        self.tenant = tenant
        self.conversations = conversations or []
        self.committed = False
        self.rolled_back = False

    def query(self, model):
        db = self

        class Q:
            def filter(self, *args, **kwargs):
                return self

            def first(self):
                return db.tenant

            def all(self):
                return db.conversations

        return Q()

    def flush(self):
        return None

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        return None


def _session():
    return SimpleNamespace(
        tenant_id=uuid.uuid4(),
        status=WhatsAppStatus.CONNECTED.value,
        active_connection_id=uuid.uuid4(),
        instance_name="t_test",
        metadata_json={},
        meta_access_token="tok",
        last_disconnected_at=None,
        provider="meta",
        meta_waba_id="998877",
    )


def test_history_webhook_saves_without_ai(monkeypatch):
    tenant = SimpleNamespace(id=uuid.uuid4(), whatsapp_status="connected")
    session = _session()
    db = _FakeDB(tenant)
    inbound = []
    outbound = []
    ai = []

    monkeypatch.setattr(processor, "SessionLocal", lambda: db)
    monkeypatch.setattr(processor, "find_session_by_phone_number_id", lambda db, phone_id: session)
    monkeypatch.setattr(
        processor,
        "save_inbound_message",
        lambda *args, **kwargs: inbound.append(kwargs) or SimpleNamespace(conversation_id=uuid.uuid4(), id=uuid.uuid4()),
    )
    monkeypatch.setattr(
        processor,
        "save_outbound_from_phone",
        lambda *args, **kwargs: outbound.append(kwargs),
    )
    monkeypatch.setattr(processor, "flush_pending_ai_replies", lambda pending: ai.extend(pending))

    result = processor.process_meta_webhook_payload(
        {
            "entry": [
                {
                    "id": "998877",
                    "changes": [
                        {
                            "field": "history",
                            "value": {
                                "metadata": {
                                    "phone_number_id": "1555",
                                    "display_phone_number": "573001112233",
                                },
                                "history": [
                                    {
                                        "metadata": {"progress": 100},
                                        "threads": [
                                            {
                                                "id": "573009998877",
                                                "messages": [
                                                    {
                                                        "from": "573009998877",
                                                        "id": "wamid.in",
                                                        "timestamp": "1700000000",
                                                        "type": "text",
                                                        "text": {"body": "hola"},
                                                    },
                                                    {
                                                        "from": "573001112233",
                                                        "id": "wamid.out",
                                                        "timestamp": "1700000001",
                                                        "type": "text",
                                                        "text": {"body": "buenas"},
                                                    },
                                                ],
                                            }
                                        ],
                                    }
                                ],
                            },
                        }
                    ],
                }
            ]
        }
    )

    assert result["ok"] is True
    assert inbound and inbound[0]["live"] is False
    assert outbound and outbound[0]["pause_ai"] is False
    assert ai == []
    assert session.metadata_json["coexistence_history_complete"] is True


def test_history_declined_does_not_fail(monkeypatch):
    tenant = SimpleNamespace(id=uuid.uuid4(), whatsapp_status="connected")
    session = _session()
    db = _FakeDB(tenant)
    monkeypatch.setattr(processor, "SessionLocal", lambda: db)
    monkeypatch.setattr(processor, "find_session_by_phone_number_id", lambda db, phone_id: session)
    monkeypatch.setattr(processor, "save_inbound_message", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no history")))
    monkeypatch.setattr(processor, "flush_pending_ai_replies", lambda pending: None)

    result = processor.process_meta_webhook_payload(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "history",
                            "value": {
                                "metadata": {"phone_number_id": "1555"},
                                "history": [{"errors": [{"code": 2593109, "title": "History sync declined"}]}],
                            },
                        }
                    ]
                }
            ]
        }
    )
    assert result["ok"] is True
    assert session.metadata_json["coexistence_history_declined"] is True


def test_business_app_echo_is_saved_as_outbound(monkeypatch):
    tenant = SimpleNamespace(id=uuid.uuid4(), whatsapp_status="connected")
    session = _session()
    db = _FakeDB(tenant)
    outbound = []
    monkeypatch.setattr(processor, "SessionLocal", lambda: db)
    monkeypatch.setattr(processor, "find_session_by_phone_number_id", lambda db, phone_id: session)
    monkeypatch.setattr(processor, "save_outbound_from_phone", lambda *a, **k: outbound.append(k))
    monkeypatch.setattr(processor, "flush_pending_ai_replies", lambda pending: None)

    processor.process_meta_webhook_payload(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "smb_message_echoes",
                            "value": {
                                "metadata": {"phone_number_id": "1555"},
                                "message_echoes": [
                                    {
                                        "from": "573001112233",
                                        "to": "573009998877",
                                        "id": "wamid.echo",
                                        "timestamp": "1700000100",
                                        "type": "text",
                                        "text": {"body": "te escribo desde la app"},
                                    }
                                ],
                            },
                        }
                    ]
                }
            ]
        }
    )
    assert outbound[0]["evolution_message_id"] == "wamid.echo"
    assert outbound[0].get("pause_ai", True) is True


def test_partner_removed_disconnects_without_touching_chats(monkeypatch):
    tenant = SimpleNamespace(id=uuid.uuid4(), whatsapp_status="connected")
    session = _session()
    db = _FakeDB(tenant)
    monkeypatch.setattr(processor, "SessionLocal", lambda: db)
    monkeypatch.setattr(processor, "find_session_by_waba_id", lambda db, waba_id: session)

    result = processor.process_meta_webhook_payload(
        {
            "entry": [
                {
                    "id": "998877",
                    "changes": [
                        {
                            "field": "account_update",
                            "value": {
                                "event": "PARTNER_REMOVED",
                                "waba_info": {"waba_id": "998877"},
                            },
                        }
                    ],
                }
            ]
        }
    )
    assert result["ok"] is True
    assert session.status == WhatsAppStatus.DISCONNECTED.value
    assert session.meta_access_token is None
    assert tenant.whatsapp_status == WhatsAppStatus.DISCONNECTED.value
    assert db.committed is True
