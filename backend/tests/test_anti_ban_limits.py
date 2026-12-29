"""Límites globales anti-ban: ritmo de envío, tope de fotos y hueco entre media."""
from __future__ import annotations

from unittest.mock import patch

from app.application.ai import ai_shortcut_service as shortcuts
from app.application.whatsapp.whatsapp_service import media_gap_seconds


def test_media_gap_is_jittered_around_config():
    with patch("app.application.whatsapp.whatsapp_service.settings.ai_media_gap_ms", 2000):
        samples = {round(media_gap_seconds(), 2) for _ in range(40)}
    assert all(1.6 <= s <= 2.6 for s in samples)
    assert len(samples) > 1
    with patch("app.application.whatsapp.whatsapp_service.settings.ai_media_gap_ms", 0):
        assert media_gap_seconds() == 0.0


def test_photo_blast_caps_come_from_settings():
    with patch("app.config.settings.ai_max_products_per_photo_reply", 2), patch(
        "app.config.settings.ai_max_photos_per_product_send", 1
    ):
        assert shortcuts._max_products_per_photo_reply() == 2
        assert shortcuts._max_photos_per_product_send() == 1
    with patch("app.config.settings.ai_max_products_per_photo_reply", 0), patch(
        "app.config.settings.ai_max_photos_per_product_send", -1
    ):
        assert shortcuts._max_products_per_photo_reply() == 1
        assert shortcuts._max_photos_per_product_send() == 1


def test_anti_ban_defaults_are_conservative():
    from app.config import Settings

    fields = Settings.model_fields
    assert fields["ai_max_sends_per_minute"].default <= 5
    assert fields["ai_media_gap_ms"].default >= 3000
    assert fields["ai_max_products_per_photo_reply"].default <= 2
    assert fields["ai_max_photos_per_product_send"].default <= 1
    assert fields["whatsapp_proactive_messages"].default is False
    assert fields["whatsapp_followup_messages"].default is False
