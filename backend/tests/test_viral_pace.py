from __future__ import annotations

import uuid
from unittest.mock import patch

from app.application.whatsapp.viral_pace_service import (
    bot_send_cap,
    is_calm_mode,
    note_customer_inbound,
)
from app.infrastructure.cache.redis_client import get_redis


def test_inbound_burst_activates_calm_mode(monkeypatch):
    monkeypatch.setattr("app.application.whatsapp.viral_pace_service.settings.viral_inbound_window_seconds", 600)
    monkeypatch.setattr("app.application.whatsapp.viral_pace_service.settings.viral_inbound_threshold", 5)
    monkeypatch.setattr("app.application.whatsapp.viral_pace_service.settings.viral_calm_seconds", 120)
    monkeypatch.setattr("app.application.whatsapp.viral_pace_service.settings.viral_max_sends_per_minute", 2)
    monkeypatch.setattr("app.application.whatsapp.viral_pace_service.settings.ai_max_sends_per_minute", 5)

    tenant_id = uuid.uuid4()
    get_redis().delete(f"wa:viral_inbound:{tenant_id}", f"wa:viral_calm:{tenant_id}")
    activated = False
    for _ in range(5):
        activated = note_customer_inbound(tenant_id) or activated
    assert activated is True
    assert is_calm_mode(tenant_id) is True
    assert bot_send_cap(tenant_id=tenant_id) == 2


def test_calm_cap_without_burst_stays_default(monkeypatch):
    monkeypatch.setattr("app.application.whatsapp.viral_pace_service.settings.ai_max_sends_per_minute", 5)
    monkeypatch.setattr("app.application.whatsapp.viral_pace_service.settings.viral_max_sends_per_minute", 2)
    tenant_id = uuid.uuid4()
    get_redis().delete(f"wa:viral_inbound:{tenant_id}", f"wa:viral_calm:{tenant_id}")
    with patch(
        "app.application.whatsapp.viral_pace_service.is_calm_mode",
        return_value=False,
    ):
        assert bot_send_cap(tenant_id=tenant_id) == 5
