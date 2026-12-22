"""Texto IA resiliente: DeepSeek, un reintento si el fallo es pasajero y luego Gemini de respaldo.

Si DeepSeek cae, el texto sale por Gemini. Si ambos fallan, se registra el error real del proveedor.
El cliente final no se entera de qué proveedor respondió; el dev recibe aviso si DeepSeek falla.
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from app.config import settings
from app.infrastructure.ai import deepseek_client, gemini_client
from app.infrastructure.ai.deepseek_client import DeepSeekError

log = logging.getLogger(__name__)

TEXT_FALLBACK = "deepseek_retry_then_gemini"
_HEALTH_KEY = "ai:provider:health"

RETRY_DELAY_SECONDS = 1.5
FLAKY_WINDOW_SECONDS = 300
FLAKY_THRESHOLD = 3
# Reintentar no arregla saldo, key ni una petición mal formada.
_NON_RETRYABLE_STATUS = frozenset({400, 401, 402, 403, 404, 422})


class AiUnavailableError(DeepSeekError):
    """Ni DeepSeek ni el respaldo respondieron."""


def is_configured() -> bool:
    return deepseek_client.is_configured() or gemini_client.is_configured()


def _remember_provider(ok: bool, error: Optional[str] = None) -> None:
    try:
        from app.infrastructure.cache.redis_client import get_redis

        payload = "ok" if ok else f"error:{(error or 'proveedor IA sin respuesta')[:240]}"
        get_redis().set(_HEALTH_KEY, payload, ex=30 * 60)
    except Exception:
        log.debug("No se pudo guardar la salud del proveedor IA", exc_info=True)


def provider_health() -> tuple[bool, Optional[str]]:
    """Último resultado real. Sin registro reciente se asume sano si hay alguna llave."""
    try:
        from app.infrastructure.cache.redis_client import get_redis

        raw = get_redis().get(_HEALTH_KEY)
    except Exception:
        raw = None
    if isinstance(raw, bytes):
        raw = raw.decode()
    if not raw or raw == "ok":
        return True, None
    if str(raw).startswith("error:"):
        return False, str(raw)[6:] or "El proveedor de IA no respondió"
    return True, None


def _is_retryable(exc: DeepSeekError) -> bool:
    return exc.status_code not in _NON_RETRYABLE_STATUS


def _report_deepseek_failure(exc: DeepSeekError) -> None:
    from app.application.monitoring.dev_alerts import alert_dev, count_in_window

    fallback = "Las respuestas siguen saliendo por Gemini." if gemini_client.is_configured() else (
        "No hay GEMINI_API_KEY de respaldo: los chats quedan en espera."
    )
    if not _is_retryable(exc):
        alert_dev(
            "ai:deepseek:rejected",
            "DeepSeek rechaza las peticiones (saldo, API key o petición inválida)",
            f"{exc}\n{fallback}",
            severity="critical",
            throttle_seconds=1800,
        )
        return
    if count_in_window("ai:deepseek:fail", FLAKY_WINDOW_SECONDS) >= FLAKY_THRESHOLD:
        alert_dev(
            "ai:deepseek:flaky",
            "DeepSeek está fallando seguido",
            f"Último error: {exc}\nLos clientes no lo notan. {fallback}",
            severity="warning",
        )


def chat_completion_tools(
    messages: list[dict[str, str]],
    *,
    tools: list[dict],
    run_tool: Callable[[str, dict], str],
    unavailable_note: str,
    temperature: float = 0.7,
    max_tokens: int = 1024,
) -> str:
    """Como chat_completion, pero la IA puede consultar herramientas. Solo DeepSeek las soporta: si falla,
    responde sin ellas y con la nota de que no pudo consultar."""
    if deepseek_client.is_configured():
        try:
            return deepseek_client.chat_completion_with_tools(
                messages,
                tools=tools,
                run_tool=run_tool,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=settings.ai_provider_timeout_seconds,
            )
        except DeepSeekError as exc:
            log.warning("DeepSeek con herramientas falló: %s", exc)
    return chat_completion(
        [*messages, {"role": "system", "content": unavailable_note}],
        temperature=temperature,
        max_tokens=max_tokens,
    )


def chat_completion(
    messages: list[dict[str, str]],
    *,
    model: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 1024,
    timeout: Optional[float] = None,
) -> str:
    effective_timeout = timeout or settings.ai_provider_timeout_seconds
    errors: list[str] = []

    if deepseek_client.is_configured():
        for attempt in (1, 2):
            try:
                text = deepseek_client.chat_completion(
                    messages,
                    model=model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=effective_timeout,
                )
                _remember_provider(True)
                return text
            except DeepSeekError as exc:
                log.warning("DeepSeek falló (intento %s): %s", attempt, exc)
                if attempt == 1 and _is_retryable(exc):
                    time.sleep(RETRY_DELAY_SECONDS)
                    continue
                errors.append(f"DeepSeek: {exc}")
                _report_deepseek_failure(exc)
                break
            except Exception as exc:
                # Un fallo inesperado de DeepSeek no debe tumbar el chat: pasa al respaldo.
                log.exception("DeepSeek falló de forma inesperada (intento %s)", attempt)
                errors.append(f"DeepSeek: {exc}")
                break

    if gemini_client.is_configured():
        last_gemini: Optional[gemini_client.GeminiError] = None
        for attempt in (1, 2):
            try:
                text = gemini_client.chat_text(
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=effective_timeout,
                )
                log.info("Respuesta IA servida por Gemini (respaldo)")
                _remember_provider(True)
                return text
            except gemini_client.GeminiError as exc:
                last_gemini = exc
                log.warning("Gemini (respaldo) falló (intento %s): %s", attempt, exc)
                transient = exc.status_code in (None, 429, 500, 502, 503, 504)
                if attempt == 1 and transient:
                    time.sleep(RETRY_DELAY_SECONDS)
                    continue
                break
        if last_gemini is not None:
            errors.append(f"Gemini: {last_gemini}")

    from app.application.monitoring.dev_alerts import alert_dev

    detail = "\n".join(errors) or "Ningún proveedor IA configurado (DEEPSEEK_API_KEY / GEMINI_API_KEY)"
    alert_dev(
        "ai:all_down",
        "La IA no responde: DeepSeek y Gemini fallaron",
        f"{detail}\nLos chats quedan en espera con reintentos automáticos y luego pasan al dueño.",
        severity="critical",
        throttle_seconds=600,
    )
    _remember_provider(False, detail)
    raise AiUnavailableError(detail)
