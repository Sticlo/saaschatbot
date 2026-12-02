"""Webhook público de WhatsApp Cloud API (Meta)."""

from __future__ import annotations

import hashlib
import hmac
import logging

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from app.application.messaging.meta_webhook_processor import process_meta_webhook_payload
from app.config import settings

log = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks/meta", tags=["webhooks-meta"])


@router.get("")
@router.get("/")
async def meta_webhook_verify(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
):
    """Handshake GET de Meta: debe devolver el challenge en texto plano (200)."""
    expected = (settings.meta_webhook_verify_token or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="META_WEBHOOK_VERIFY_TOKEN no configurado")

    mode = (hub_mode or "").strip()
    token = (hub_verify_token or "").strip()
    # Meta manda challenge como string; aceptamos vacío solo si viene el query param.
    if hub_challenge is None:
        log.warning("Webhook Meta verify rechazado: falta hub.challenge")
        raise HTTPException(status_code=403, detail="Verificacion de webhook rechazada")

    if mode != "subscribe":
        log.warning("Webhook Meta verify rechazado: hub.mode=%r", mode)
        raise HTTPException(status_code=403, detail="Verificacion de webhook rechazada")

    if len(token) != len(expected) or not hmac.compare_digest(token, expected):
        log.warning("Webhook Meta verify rechazado: verify_token no coincide")
        raise HTTPException(status_code=403, detail="Verificacion de webhook rechazada")

    return PlainTextResponse(content=str(hub_challenge), status_code=200, media_type="text/plain")


def _signature_ok(raw_body: bytes, signature_header: str | None) -> bool:
    secret = (settings.meta_app_secret or "").strip()
    if not secret:
        # En desarrollo se permite sin firma; en prod el secret debe estar.
        return not settings.is_production()
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    received = signature_header.split("=", 1)[1].strip()
    return hmac.compare_digest(expected, received)


@router.post("")
@router.post("/")
async def meta_webhook_receive(request: Request):
    raw = await request.body()
    sig = request.headers.get("x-hub-signature-256")
    if not _signature_ok(raw, sig):
        log.warning("Webhook Meta rechazado: firma inválida")
        raise HTTPException(status_code=401, detail="Firma inválida")

    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="JSON inválido") from exc

    try:
        result = await run_in_threadpool(process_meta_webhook_payload, payload)
    except Exception as exc:
        log.exception("Error procesando webhook Meta")
        raise HTTPException(status_code=500, detail="Error procesando webhook") from exc

    return {"received": True, **(result if isinstance(result, dict) else {})}
