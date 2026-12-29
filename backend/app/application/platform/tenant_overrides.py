"""Excepciones por empresa: lo que el dueño de la plataforma da o quita por encima del plan."""
from __future__ import annotations

from typing import Any, Optional

from app.domain.entities import Tenant

# Sin ajuste, cada función está disponible y cada límite sale del plan.
FEATURES = {
    "ai_replies": "La IA responde chats",
    "ai_booking": "La IA puede agendar citas",
    "google_calendar": "Conectar Google Calendar",
    "shopify": "Conectar Shopify",
    "siigo": "Conectar Siigo",
    "site_connection": "Conectar la página web",
    "quotes": "Cotizador y recibos",
    "catalog_files": "Subir catálogo PDF o foto a los atajos",
    # Opt-in: solo negocios como Costuras (varias asesoras + marca de chat).
    "chat_assignees": "Equipo de asesores y marca «de quién es el chat»",
}
LIMITS = {
    "ai_monthly_replies": "Respuestas de IA por mes",
    "ai_daily_replies": "Respuestas de IA por día (0 = sin límite)",
    "ai_daily_classifications": "Clasificaciones de IA por día (0 = sin límite)",
    "max_team_members": "Usuarios del equipo",
    # 0 = comportamiento normal. Ej. 3 = no marcar «interesado» hasta 3 msgs reales del cliente.
    "interest_min_client_messages": "Msgs del cliente antes de marcar interesado (0 = normal)",
    # Tope de mensajes de la IA por minuto en ese WhatsApp (0 = usar el default del servidor).
    "ai_max_sends_per_minute": "Envíos de IA por minuto (protege el número en picos)",
}
# Ajustes de texto (no son límites numéricos del plan).
SETTINGS = {
    "reservation_notify_email": "Correo al que avisar cuando el cliente envía datos de reserva",
}
MAX_NOTE_CHARS = 2000
MAX_SETTING_CHARS = 200


def tenant_overrides(tenant: Optional[Tenant]) -> dict[str, Any]:
    raw = getattr(tenant, "platform_overrides", None)
    return raw if isinstance(raw, dict) else {}


def feature_allowed(tenant: Optional[Tenant], key: str) -> bool:
    features = tenant_overrides(tenant).get("features")
    if not isinstance(features, dict) or key not in features:
        # Asesoras / marca de chat: apagado por defecto (1 dueño, 1 WhatsApp).
        if key == "chat_assignees":
            return False
        return True
    return bool(features[key])


def limit_override(tenant: Optional[Tenant], key: str) -> Optional[int]:
    limits = tenant_overrides(tenant).get("limits")
    if not isinstance(limits, dict) or limits.get(key) is None:
        return None
    try:
        return max(0, int(limits[key]))
    except (TypeError, ValueError):
        return None


def setting_override(tenant: Optional[Tenant], key: str) -> Optional[str]:
    settings = tenant_overrides(tenant).get("settings")
    if not isinstance(settings, dict) or key not in SETTINGS:
        return None
    value = settings.get(key)
    if value is None:
        return None
    text = str(value).strip()[:MAX_SETTING_CHARS]
    return text or None


def normalize_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    """Solo claves conocidas; un valor None borra el ajuste y vuelve a lo del plan."""
    out: dict[str, Any] = {}
    features = {
        key: bool(value)
        for key, value in (raw.get("features") or {}).items()
        if key in FEATURES and value is not None
    }
    if features:
        out["features"] = features
    limits: dict[str, int] = {}
    for key, value in (raw.get("limits") or {}).items():
        if key not in LIMITS or value is None or value == "":
            continue
        try:
            limits[key] = max(0, min(int(value), 1_000_000))
        except (TypeError, ValueError):
            raise ValueError(f"Límite inválido: {LIMITS[key]}") from None
    if limits:
        out["limits"] = limits
    settings: dict[str, str] = {}
    for key, value in (raw.get("settings") or {}).items():
        if key not in SETTINGS or value is None or value == "":
            continue
        text = str(value).strip()[:MAX_SETTING_CHARS]
        if key.endswith("_email") and "@" not in text:
            raise ValueError(f"Correo inválido: {SETTINGS[key]}")
        if text:
            settings[key] = text
    if settings:
        out["settings"] = settings
    note = str(raw.get("note") or "").strip()[:MAX_NOTE_CHARS]
    if note:
        out["note"] = note
    return out
