"""Smoke tests del camino Meta Cloud API (sin red)."""

from __future__ import annotations

from app.application.messaging.message_service import extract_whatsapp_message_id
from app.application.messaging.meta_webhook_processor import _message_body
from app.application.whatsapp.meta_cloud_service import is_meta_session
from app.domain.entities.whatsapp_session import WhatsAppSession


def test_extract_wamid_from_cloud_send_response():
    payload = {
        "messaging_product": "whatsapp",
        "contacts": [{"input": "573001234567", "wa_id": "573001234567"}],
        "messages": [{"id": "wamid.HBgNNTU0MTEyMzQ1Njc4FQIAERgSM0Y4QjE2QjA5"}],
    }
    assert extract_whatsapp_message_id(payload) == "wamid.HBgNNTU0MTEyMzQ1Njc4FQIAERgSM0Y4QjE2QjA5"


def test_meta_message_body_text_and_media():
    assert _message_body({"type": "text", "text": {"body": "Hola"}}) == "Hola"
    assert _message_body({"type": "image", "image": {}}) == "[imagen]"
    assert _message_body({"type": "audio", "audio": {}}) == "[nota de voz]"


def test_is_meta_session():
    s = WhatsAppSession(instance_name="t_test", provider="meta")
    assert is_meta_session(s) is True
    s.provider = "evolution"
    assert is_meta_session(s) is False


def test_meta_access_token_is_encrypted_and_not_in_status_schema():
    from app.application.whatsapp.meta_cloud_service import meta_creds, read_meta_access_token
    from app.presentation.schemas.whatsapp import WhatsAppConnectResponse, WhatsAppStatusResponse
    from app.shared.core import secret_box

    plain = "EAAB-token-de-prueba-whatsapp-cloud"
    session = WhatsAppSession(
        instance_name="t_test",
        provider="meta",
        meta_phone_number_id="12345",
        meta_access_token=secret_box.encrypt(plain),
    )
    assert session.meta_access_token != plain
    assert session.meta_access_token.startswith("gAAAAA")
    assert read_meta_access_token(session) == plain
    assert meta_creds(session) == ("12345", plain)

    session.meta_access_token = plain
    assert read_meta_access_token(session) == plain

    for schema in (WhatsAppStatusResponse, WhatsAppConnectResponse):
        assert "meta_access_token" not in schema.model_fields
        assert "access_token" not in schema.model_fields
