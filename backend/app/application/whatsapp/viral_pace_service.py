"""Picos virales: si entran demasiados mensajes de golpe, la IA baja el ritmo de envío.

WhatsApp suele tumbar la sesión vinculada (device_removed) cuando un número dispara
decenas de respuestas automáticas en minutos. Este módulo detecta la avalancha y
pone al negocio en «modo calma» un rato: menos envíos por minuto, cola ordenada.
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Optional, Union

from app.config import settings
from app.infrastructure.cache.redis_client import get_redis

log = logging.getLogger(__name__)

TenantId = Union[uuid.UUID, str]


def _inbound_key(tenant_id: TenantId) -> str:
    return f"wa:viral_inbound:{tenant_id}"


def _calm_key(tenant_id: TenantId) -> str:
    return f"wa:viral_calm:{tenant_id}"


def note_customer_inbound(tenant_id: TenantId) -> bool:
    """Registra un mensaje entrante del cliente. True = acaba de activarse el modo calma."""
    window = int(getattr(settings, "viral_inbound_window_seconds", 600) or 0)
    threshold = int(getattr(settings, "viral_inbound_threshold", 40) or 0)
    calm_for = int(getattr(settings, "viral_calm_seconds", 7200) or 0)
    if window <= 0 or threshold <= 0 or calm_for <= 0:
        return False
    try:
        client = get_redis()
        key = _inbound_key(tenant_id)
        now = time.time()
        member = f"{now}:{uuid.uuid4().hex[:10]}"
        pipe = client.pipeline()
        pipe.zadd(key, {member: now})
        pipe.zremrangebyscore(key, 0, now - window)
        pipe.zcard(key)
        pipe.expire(key, window + 60)
        _, _, count, _ = pipe.execute()
        if int(count) < threshold:
            return False
        if client.set(_calm_key(tenant_id), str(int(count)), nx=True, ex=calm_for):
            log.warning(
                "Modo calma viral tenant=%s: %s msgs en %ss → tope de envío bajado %ss",
                tenant_id,
                count,
                window,
                calm_for,
            )
            return True
        return False
    except Exception:
        log.debug("No se pudo registrar ritmo viral tenant=%s", tenant_id, exc_info=True)
        return False


def is_calm_mode(tenant_id: Optional[TenantId]) -> bool:
    if not tenant_id:
        return False
    try:
        return bool(get_redis().exists(_calm_key(tenant_id)))
    except Exception:
        return False


def bot_send_cap(*, tenant: Any = None, tenant_id: Optional[TenantId] = None) -> int:
    """Envíos de la IA por minuto (más bajo en modo calma o con override del negocio)."""
    tid = tenant_id or getattr(tenant, "id", None)
    base = int(settings.ai_max_sends_per_minute or 0)
    if tenant is not None:
        try:
            from app.application.platform.tenant_overrides import limit_override

            override = limit_override(tenant, "ai_max_sends_per_minute")
            if override is not None:
                base = override
        except Exception:
            pass
    if is_calm_mode(tid):
        calm_cap = int(getattr(settings, "viral_max_sends_per_minute", 2) or 2)
        if base <= 0:
            return max(1, calm_cap)
        return max(1, min(base, calm_cap))
    return base
