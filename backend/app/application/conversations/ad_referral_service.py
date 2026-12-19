"""Guarda el anuncio de Meta cuando un chat nace de un clic a WhatsApp."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.domain.entities import Conversation


def _clip(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def apply_ad_referral(conversation: Conversation, referral: Any) -> bool:
    """El último clic gana. Devuelve True si el chat quedó marcado como venido de un anuncio."""
    if not isinstance(referral, dict):
        return False
    source_id = _clip(referral.get("source_id"), 80)
    headline = _clip(referral.get("headline"), 200)
    body = _clip(referral.get("body"), 500)
    source_url = _clip(referral.get("source_url"), 500)
    clid = _clip(referral.get("ctwa_clid"), 200)
    source_type = _clip(referral.get("source_type"), 20)
    if not (source_id or headline or body or source_url or clid):
        return False
    conversation.ad_source_id = source_id or None
    conversation.ad_source_type = source_type or None
    conversation.ad_headline = headline or None
    conversation.ad_body = body or None
    conversation.ad_source_url = source_url or None
    if clid:
        conversation.ad_ctwa_clid = clid
    conversation.ad_referred_at = datetime.now(timezone.utc)
    return True
