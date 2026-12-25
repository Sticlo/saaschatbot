"""El QR sigue en las cuentas que ya existían. Las nuevas se conectan con WhatsApp Business."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.presentation.api import whatsapp as whatsapp_api

OLD = datetime(2026, 11, 13, tzinfo=timezone.utc)
NEW = datetime(2026, 12, 26, 15, tzinfo=timezone.utc)


def _tenant(created_at=OLD):
    return SimpleNamespace(id=uuid.uuid4(), created_at=created_at)


def _db(session, emails: list[str]):
    db = MagicMock()

    def query(model):
        result = MagicMock()
        name = getattr(model, "__name__", "")
        if name == "User" or getattr(model, "key", "") == "email":
            result.filter.return_value.all.return_value = [(email,) for email in emails]
        else:
            result.filter.return_value.first.return_value = session
        return result

    db.query.side_effect = query
    return db


def _official_on(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123")
    monkeypatch.setattr(whatsapp_api, "OFFICIAL_CONNECT_OFFERED", True)


def test_qr_stays_available_while_official_signup_is_off(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "")
    whatsapp_api._reject_new_qr_when_official_signup_is_on(_db(None, []), _tenant(NEW))


def test_existing_account_keeps_qr(monkeypatch):
    _official_on(monkeypatch)
    session = SimpleNamespace(provider="evolution", last_connected_at=None, status="disconnected")
    tenant = _tenant(OLD)
    whatsapp_api._reject_new_qr_when_official_signup_is_on(_db(session, ["hotel@test.com"]), tenant)
    assert whatsapp_api._tenant_may_use_legacy_qr(_db(session, ["hotel@test.com"]), tenant, session)


def test_legacy_email_keeps_qr_even_if_the_account_is_new(monkeypatch):
    _official_on(monkeypatch)
    session = SimpleNamespace(provider="evolution", last_connected_at=None, status="disconnected")
    tenant = _tenant(NEW)
    whatsapp_api._reject_new_qr_when_official_signup_is_on(
        _db(session, ["hotelcannesmedellin@gmail.com"]), tenant
    )
    assert whatsapp_api._tenant_may_use_legacy_qr(
        _db(session, ["hotelcannesmedellin@gmail.com"]), tenant, session
    )


def test_new_account_cannot_start_qr(monkeypatch):
    _official_on(monkeypatch)
    session = SimpleNamespace(provider="evolution", last_connected_at=None, status="disconnected")
    tenant = _tenant(NEW)
    with pytest.raises(HTTPException) as exc:
        whatsapp_api._reject_new_qr_when_official_signup_is_on(_db(session, ["nuevo@test.com"]), tenant)
    assert exc.value.status_code == 409
    assert not whatsapp_api._tenant_may_use_legacy_qr(_db(session, ["nuevo@test.com"]), tenant, session)


def test_existing_account_can_return_to_qr_after_official_disconnect(monkeypatch):
    _official_on(monkeypatch)
    session = SimpleNamespace(
        provider="meta",
        last_connected_at=datetime.now(timezone.utc),
        status="disconnected",
        metadata_json={},
    )
    tenant = _tenant(OLD)
    whatsapp_api._reject_new_qr_when_official_signup_is_on(_db(session, ["otro@test.com"]), tenant)
    assert whatsapp_api._tenant_may_use_legacy_qr(_db(session, ["otro@test.com"]), tenant, session)


def test_new_account_reconnects_official_whatsapp_not_qr(monkeypatch):
    _official_on(monkeypatch)
    session = SimpleNamespace(
        provider="meta",
        last_connected_at=datetime.now(timezone.utc),
        status="disconnected",
        metadata_json={},
    )
    tenant = _tenant(NEW)
    with pytest.raises(HTTPException) as exc:
        whatsapp_api._reject_new_qr_when_official_signup_is_on(_db(session, ["nuevo@test.com"]), tenant)
    assert exc.value.status_code == 409
    assert "WhatsApp Business" in exc.value.detail


def test_connected_meta_session_is_not_replaced_by_qr(monkeypatch):
    _official_on(monkeypatch)
    session = SimpleNamespace(
        provider="meta",
        last_connected_at=datetime.now(timezone.utc),
        status="connected",
        metadata_json={},
    )
    tenant = _tenant(OLD)
    with pytest.raises(HTTPException) as exc:
        whatsapp_api._reject_new_qr_when_official_signup_is_on(_db(session, ["otro@test.com"]), tenant)
    assert exc.value.status_code == 409
    assert not whatsapp_api._tenant_may_use_legacy_qr(_db(session, ["otro@test.com"]), tenant, session)
