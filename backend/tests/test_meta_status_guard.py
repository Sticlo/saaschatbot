"""Una sesión de Meta nunca se revisa contra el gateway de Evolution (lo marcaría caído por error)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.application.whatsapp import whatsapp_service


def test_refresh_never_queries_evolution_for_meta_session(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("no debe consultar Evolution para una sesión de Meta")

    monkeypatch.setattr(whatsapp_service, "fetch_gateway_snapshot", boom)
    session = SimpleNamespace(
        provider="meta",
        status="connected",
        phone_number="+15551602680",
        instance_name="t_meta",
        bound_owner_jid=None,
    )
    tenant = SimpleNamespace(whatsapp_status="connected")

    result = whatsapp_service.refresh_session_status(None, tenant, session)

    assert result.status_changed is False
    assert session.status == "connected"
    assert tenant.whatsapp_status == "connected"
    assert session.phone_number == "+15551602680"


@pytest.mark.parametrize("provider", ["evolution", None])
def test_refresh_still_checks_non_meta_sessions(monkeypatch, provider):
    seen = []

    def fake_snapshot(name):
        seen.append(name)
        raise RuntimeError("corte controlado para la prueba")

    monkeypatch.setattr(whatsapp_service, "fetch_gateway_snapshot", fake_snapshot)
    session = SimpleNamespace(
        provider=provider,
        status="connected",
        phone_number="+15551602680",
        instance_name="t_evo",
        bound_owner_jid=None,
    )

    with pytest.raises(RuntimeError):
        whatsapp_service.refresh_session_status(None, SimpleNamespace(whatsapp_status="connected"), session)

    assert seen == ["t_evo"]
