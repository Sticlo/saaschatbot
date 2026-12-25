"""Embedded Signup (Tech Provider): flag, canje de code y suscripción WABA (sin red)."""

from __future__ import annotations

import httpx
import pytest

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.config import settings
from app.infrastructure.meta.cloud_api_client import MetaCloudAPIClient, MetaCloudAPIError
from app.presentation.api import whatsapp as whatsapp_api
from app.presentation.api.whatsapp import meta_embedded_signup_config


def _config_call(tenant):
    current = SimpleNamespace(tenant_id=tenant.id if tenant else uuid.uuid4())
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = tenant
    return meta_embedded_signup_config(current=current, db=db)


def test_config_disabled_without_config_id(monkeypatch):
    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "")
    monkeypatch.setattr(settings, "meta_app_id", "2160290987963998")
    monkeypatch.setattr(whatsapp_api, "_tenant_allows_meta_cloud", lambda db, tenant: True)
    out = _config_call(SimpleNamespace(id=uuid.uuid4()))
    assert out.enabled is False
    assert out.allowed is True
    assert out.config_id is None
    assert out.app_id is None


def test_config_offers_official_connect_when_signup_is_configured(monkeypatch):
    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123456789")
    monkeypatch.setattr(settings, "meta_app_id", "2160290987963998")
    monkeypatch.setattr(whatsapp_api, "_tenant_allows_meta_cloud", lambda db, tenant: True)
    out = _config_call(SimpleNamespace(id=uuid.uuid4()))
    assert out.enabled is True
    assert out.config_id == "123456789"
    assert out.app_id == "2160290987963998"


def test_config_enabled_exposes_public_ids_only(monkeypatch):
    monkeypatch.setattr(whatsapp_api, "OFFICIAL_CONNECT_OFFERED", True)
    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123456789")
    monkeypatch.setattr(settings, "meta_app_id", "2160290987963998")
    monkeypatch.setattr(settings, "meta_embedded_signup_feature_type", "whatsapp_business_app_onboarding")
    monkeypatch.setattr(whatsapp_api, "_tenant_allows_meta_cloud", lambda db, tenant: True)
    out = _config_call(SimpleNamespace(id=uuid.uuid4()))
    assert out.enabled is True
    assert out.allowed is True
    assert out.config_id == "123456789"
    assert out.app_id == "2160290987963998"
    assert out.feature_type == "whatsapp_business_app_onboarding"
    # El secreto nunca viaja al navegador.
    assert "secret" not in out.model_dump_json().lower()


def test_config_stays_hidden_when_tenant_cannot_use_official_api(monkeypatch):
    monkeypatch.setattr(whatsapp_api, "OFFICIAL_CONNECT_OFFERED", True)
    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123456789")
    monkeypatch.setattr(settings, "meta_app_id", "2160290987963998")
    monkeypatch.setattr(whatsapp_api, "_tenant_allows_meta_cloud", lambda db, tenant: False)
    out = _config_call(SimpleNamespace(id=uuid.uuid4()))
    assert out.enabled is True
    assert out.allowed is False
    assert out.config_id == "123456789"


def test_exchange_requires_app_secret(monkeypatch):
    monkeypatch.setattr(settings, "meta_app_id", "2160290987963998")
    monkeypatch.setattr(settings, "meta_app_secret", "")
    with pytest.raises(MetaCloudAPIError):
        MetaCloudAPIClient().exchange_embedded_signup_code(code="abc")


def test_exchange_returns_access_token(monkeypatch):
    monkeypatch.setattr(settings, "meta_app_id", "2160290987963998")
    monkeypatch.setattr(settings, "meta_app_secret", "shh")
    monkeypatch.setattr(settings, "meta_graph_api_version", "v21.0")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v21.0/oauth/access_token"
        assert request.url.params["code"] == "code-123"
        return httpx.Response(200, json={"access_token": "EAAB-test-token"})

    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        return real_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.infrastructure.meta.cloud_api_client.httpx.Client", fake_client)
    token = MetaCloudAPIClient().exchange_embedded_signup_code(code="code-123")
    assert token == "EAAB-test-token"


def test_register_phone_posts_pin(monkeypatch):
    monkeypatch.setattr(settings, "meta_graph_api_version", "v21.0")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v21.0/1099/register"
        assert request.headers["authorization"] == "Bearer tok"
        body = request.read().decode()
        assert '"messaging_product":"whatsapp"' in body.replace(" ", "")
        assert '"pin":"123456"' in body.replace(" ", "")
        return httpx.Response(200, json={"success": True})

    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        return real_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.infrastructure.meta.cloud_api_client.httpx.Client", fake_client)
    out = MetaCloudAPIClient().register_phone_number(
        phone_number_id="1099",
        access_token="tok",
        pin="123456",
    )
    assert out["success"] is True


def test_exchange_error_surfaces_meta_message(monkeypatch):
    monkeypatch.setattr(settings, "meta_app_id", "2160290987963998")
    monkeypatch.setattr(settings, "meta_app_secret", "shh")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "Invalid verification code"}})

    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        return real_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.infrastructure.meta.cloud_api_client.httpx.Client", fake_client)
    with pytest.raises(MetaCloudAPIError, match="Invalid verification code"):
        MetaCloudAPIClient().exchange_embedded_signup_code(code="bad")
