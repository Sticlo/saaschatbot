"""Verificación GET + POST del webhook Meta Cloud API (sin DB ni red externa)."""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def meta_client(monkeypatch):
    """App mínima solo con el router Meta — evita create_all / Postgres del conftest."""
    from app.config import settings
    from app.presentation.api import meta_webhooks

    monkeypatch.setattr(settings, "meta_webhook_verify_token", "dev-meta-verify-local")
    monkeypatch.setattr(settings, "meta_app_secret", "")
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(
        meta_webhooks,
        "process_meta_webhook_payload",
        lambda payload: {"ok": True, "processed": 0, "statuses": 0},
    )

    app = FastAPI()
    app.include_router(meta_webhooks.router)
    with TestClient(app) as client:
        yield client


def test_meta_verify_requires_configured_token(meta_client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_webhook_verify_token", "")
    res = meta_client.get(
        "/webhooks/meta",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "x",
            "hub.challenge": "123",
        },
    )
    assert res.status_code == 503


def test_meta_verify_rejects_bad_token_or_mode(meta_client):
    bad_token = meta_client.get(
        "/webhooks/meta",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "otro-token",
            "hub.challenge": "abc",
        },
    )
    assert bad_token.status_code == 403

    bad_mode = meta_client.get(
        "/webhooks/meta",
        params={
            "hub.mode": "unsubscribe",
            "hub.verify_token": "dev-meta-verify-local",
            "hub.challenge": "abc",
        },
    )
    assert bad_mode.status_code == 403

    missing_challenge = meta_client.get(
        "/webhooks/meta",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "dev-meta-verify-local",
        },
    )
    assert missing_challenge.status_code == 403


def test_meta_verify_returns_plain_challenge(meta_client):
    res = meta_client.get(
        "/webhooks/meta",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "dev-meta-verify-local",
            "hub.challenge": "omitel_challenge_42",
        },
    )
    assert res.status_code == 200
    assert res.text == "omitel_challenge_42"
    assert "text/plain" in (res.headers.get("content-type") or "")


def test_meta_verify_accepts_trailing_slash_and_strips_token(meta_client):
    res = meta_client.get(
        "/webhooks/meta/",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "  dev-meta-verify-local  ",
            "hub.challenge": "ok",
        },
    )
    assert res.status_code == 200
    assert res.text == "ok"


def test_meta_post_allows_unsigned_outside_production(meta_client):
    res = meta_client.post(
        "/webhooks/meta",
        json={"object": "whatsapp_business_account", "entry": []},
    )
    assert res.status_code == 200
    assert res.json().get("received") is True


def test_meta_post_rejects_bad_signature_in_production(meta_client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "meta_app_secret", "test-app-secret")
    res = meta_client.post(
        "/webhooks/meta",
        json={"object": "whatsapp_business_account", "entry": []},
        headers={"X-Hub-Signature-256": "sha256=deadbeef"},
    )
    assert res.status_code == 401


def test_meta_post_accepts_valid_signature(meta_client, monkeypatch):
    from app.config import settings

    secret = "test-app-secret"
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "meta_app_secret", secret)
    payload = {"object": "whatsapp_business_account", "entry": []}
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    dig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    res = meta_client.post(
        "/webhooks/meta",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": f"sha256={dig}",
        },
    )
    assert res.status_code == 200
    assert res.json().get("received") is True
