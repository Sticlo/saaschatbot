"""El QR queda disponible para todos mientras la API oficial no esté lista al 100%."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.presentation.api import whatsapp as whatsapp_api


def _tenant():
    return SimpleNamespace(id=uuid.uuid4())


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


def test_qr_stays_available_while_official_signup_is_off(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "")
    whatsapp_api._reject_new_qr_when_official_signup_is_on(_db(None, []), _tenant())


def test_new_account_can_start_qr_when_official_signup_is_on(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123")
    session = SimpleNamespace(provider="evolution", last_connected_at=None, status="disconnected")
    whatsapp_api._reject_new_qr_when_official_signup_is_on(
        _db(session, ["nuevo@test.com"]), _tenant()
    )
    assert whatsapp_api._tenant_may_use_legacy_qr(_db(session, ["nuevo@test.com"]), _tenant(), session)


def test_authorized_email_can_still_use_qr(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123")
    session = SimpleNamespace(provider="evolution", last_connected_at=None, status="disconnected")
    whatsapp_api._reject_new_qr_when_official_signup_is_on(
        _db(session, ["hotelcannesmedellin@gmail.com"]), _tenant()
    )


def test_any_email_can_use_qr_when_official_signup_is_on(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123")
    session = SimpleNamespace(provider="evolution", last_connected_at=None, status="disconnected")
    whatsapp_api._reject_new_qr_when_official_signup_is_on(
        _db(session, ["kofix459@gmail.com"]), _tenant()
    )


def test_previously_linked_account_can_use_qr(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123")
    session = SimpleNamespace(
        provider="evolution",
        last_connected_at=datetime.now(timezone.utc),
        status="disconnected",
    )
    whatsapp_api._reject_new_qr_when_official_signup_is_on(
        _db(session, ["otro@test.com"]), _tenant()
    )


def test_account_can_return_to_qr_after_unfinished_migration(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123")
    session = SimpleNamespace(
        provider="evolution",
        last_connected_at=datetime.now(timezone.utc),
        status="disconnected",
        metadata_json={"official_migration": True},
    )
    whatsapp_api._reject_new_qr_when_official_signup_is_on(
        _db(session, ["otro@test.com"]), _tenant()
    )


def test_disconnected_meta_session_can_return_to_qr(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123")
    session = SimpleNamespace(
        provider="meta",
        last_connected_at=datetime.now(timezone.utc),
        status="disconnected",
        metadata_json={},
    )
    whatsapp_api._reject_new_qr_when_official_signup_is_on(
        _db(session, ["otro@test.com"]), _tenant()
    )
    assert whatsapp_api._tenant_may_use_legacy_qr(_db(session, ["otro@test.com"]), _tenant(), session)


def test_connected_meta_session_is_not_replaced_by_qr(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "meta_embedded_signup_config_id", "123")
    session = SimpleNamespace(
        provider="meta",
        last_connected_at=datetime.now(timezone.utc),
        status="connected",
        metadata_json={},
    )
    with pytest.raises(HTTPException) as exc:
        whatsapp_api._reject_new_qr_when_official_signup_is_on(
            _db(session, ["otro@test.com"]), _tenant()
        )
    assert exc.value.status_code == 409
    assert not whatsapp_api._tenant_may_use_legacy_qr(_db(session, ["otro@test.com"]), _tenant(), session)
