from datetime import datetime, timezone
from types import SimpleNamespace

from app.application.conversations.ad_referral_service import apply_ad_referral
from app.application.messaging import meta_webhook_processor as processor
from app.presentation.schemas.whatsapp import serialize_conversation


def test_referral_marks_the_chat_and_keeps_click_id_off_the_panel():
    conversation = SimpleNamespace(
        ad_source_id=None,
        ad_source_type=None,
        ad_headline=None,
        ad_body=None,
        ad_source_url=None,
        ad_ctwa_clid=None,
        ad_referred_at=None,
        contact_name="Laura",
        contact_phone="573001112233",
        contact_jid="573001112233@s.whatsapp.net",
        assigned_user_id=None,
        id="11111111-1111-1111-1111-111111111111",
        tenant_id="22222222-2222-2222-2222-222222222222",
        mode="auto",
        ai_active=False,
        ai_override_global=False,
        bait_sent=False,
        imported_legacy=False,
        status="active",
        interest_status="interested",
        client_notes=None,
        is_archived=False,
        unread_count=1,
        last_message_at=None,
        created_at=datetime(2026, 12, 18, tzinfo=timezone.utc),
    )
    assert apply_ad_referral(
        conversation,
        {
            "source_id": "12001",
            "source_type": "ad",
            "headline": "Mesa para hoy",
            "body": "Reserva por WhatsApp",
            "source_url": "https://fb.me/anuncio",
            "ctwa_clid": "clid-secreto",
        },
    )
    payload = serialize_conversation(conversation)
    assert payload["from_ad"] is True
    assert payload["ad_headline"] == "Mesa para hoy"
    assert payload["ad_source_id"] == "12001"
    assert "ad_ctwa_clid" not in payload
    assert "clid-secreto" not in str(payload)


def test_empty_referral_does_not_mark_the_chat():
    conversation = SimpleNamespace(ad_referred_at=None)
    assert apply_ad_referral(conversation, {"headline": "  "}) is False
    assert conversation.ad_referred_at is None


def test_webhook_passes_the_ad_referral(monkeypatch):
    import uuid

    tenant = SimpleNamespace(id=uuid.uuid4(), whatsapp_status="connected")
    session = SimpleNamespace(
        tenant_id=tenant.id,
        status="connected",
        active_connection_id=uuid.uuid4(),
        instance_name="t_test",
        metadata_json={},
    )
    captured = {}

    class FakeDB:
        def query(self, model):
            return self

        def filter(self, *args, **kwargs):
            return self

        def first(self):
            return tenant

        def commit(self):
            return None

        def rollback(self):
            return None

        def close(self):
            return None

    monkeypatch.setattr(processor, "SessionLocal", lambda: FakeDB())
    monkeypatch.setattr(processor, "find_session_by_phone_number_id", lambda db, phone_id: session)
    monkeypatch.setattr(
        processor,
        "save_inbound_message",
        lambda *args, **kwargs: captured.update(kwargs) or SimpleNamespace(conversation_id=uuid.uuid4(), id=uuid.uuid4()),
    )
    monkeypatch.setattr(processor, "flush_pending_ai_replies", lambda pending: None)

    processor.process_meta_webhook_payload(
        {
            "entry": [
                {
                    "id": "998877",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": "1555"},
                                "contacts": [{"wa_id": "573001112233", "profile": {"name": "Laura"}}],
                                "messages": [
                                    {
                                        "from": "573001112233",
                                        "id": "wamid.ad",
                                        "timestamp": "1766000000",
                                        "type": "text",
                                        "text": {"body": "Hola, vi el anuncio"},
                                        "referral": {
                                            "source_id": "12001",
                                            "headline": "Mesa para hoy",
                                            "ctwa_clid": "clid-1",
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                }
            ]
        }
    )
    assert captured["ad_referral"]["headline"] == "Mesa para hoy"
    assert captured["ad_referral"]["source_id"] == "12001"
