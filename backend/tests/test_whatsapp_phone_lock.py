"""El WhatsApp del negocio no puede ser el celular personal de un asesor."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.application.whatsapp.whatsapp_service import (
    assert_pairing_matches_lock,
    locked_whatsapp_phone,
    lock_whatsapp_phone,
    phones_match,
    WhatsAppGatewayError,
)


def test_phones_match_ignores_format():
    assert phones_match("+573219486829", "321 948 6829")
    assert phones_match("+573219486829", "+57 3219486829")
    assert not phones_match("+573219486829", "+573214725900")


def test_assert_pairing_rejects_other_number():
    tenant = SimpleNamespace(whatsapp_phone_lock="+573219486829")
    assert locked_whatsapp_phone(tenant) == "+573219486829"
    assert_pairing_matches_lock(tenant, "+573219486829")
    with pytest.raises(WhatsAppGatewayError, match="solo puede vincular"):
        assert_pairing_matches_lock(tenant, "+573214725900")


def test_lock_whatsapp_phone_normalizes():
    tenant = SimpleNamespace(whatsapp_phone_lock=None)
    lock_whatsapp_phone(tenant, "3219486829")
    assert tenant.whatsapp_phone_lock == "+573219486829"
