"""Cobro con el botón de pagos de Bold. La llave secreta no sale del servidor."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from typing import Any, Optional
from urllib.parse import quote

import httpx

from app.config import settings

log = logging.getLogger(__name__)

BOLD_VOUCHER_URL = "https://payments.api.bold.co/v2/payment-voucher"


class BoldError(RuntimeError):
    pass


def bold_enabled() -> bool:
    return bool((settings.bold_identity_key or "").strip() and (settings.bold_secret_key or "").strip())


def charge_amount_cop(email: str, amount_cop: int) -> int:
    """El precio público no cambia. Solo el correo de prueba paga el valor especial."""
    payer = (email or "").strip().lower()
    test_email = (settings.bold_test_payer_email or "").strip().lower()
    test_amount = int(settings.bold_test_amount_cop or 0)
    if payer and test_email and payer == test_email and test_amount > 0:
        return test_amount
    return int(amount_cop)


def bold_integrity_signature(order_id: str, amount_cop: int, currency: str = "COP") -> str:
    secret = (settings.bold_secret_key or "").strip()
    raw = f"{order_id}{int(amount_cop)}{currency}{secret}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def bold_return_url(path: str, reference: str) -> str:
    base = settings.site_public_url.rstrip("/").replace("://127.0.0.1", "://localhost")
    return f"{base}{path}?checkout=done&ref={quote(reference)}"


def fetch_bold_voucher(reference: str) -> Optional[dict[str, Any]]:
    identity = (settings.bold_identity_key or "").strip()
    if not identity or not reference:
        return None
    try:
        response = httpx.get(
            f"{BOLD_VOUCHER_URL}/{quote(reference, safe='')}",
            headers={"Authorization": f"x-api-key {identity}"},
            timeout=15,
        )
    except httpx.HTTPError as exc:
        log.warning("Bold voucher request failed ref=%s: %s", reference, exc)
        return None
    if response.status_code == 404:
        return {"payment_status": "NO_TRANSACTION_FOUND", "reference_id": reference}
    if response.status_code >= 400:
        log.warning("Bold voucher HTTP %s ref=%s", response.status_code, reference)
        return None
    data = response.json()
    if isinstance(data, dict) and isinstance(data.get("payload"), dict) and "payment_status" not in data:
        return data["payload"]
    return data if isinstance(data, dict) else None


def bold_voucher_matches(voucher: dict[str, Any], *, reference: str, amount_cop: int) -> bool:
    ref = str(voucher.get("reference_id") or voucher.get("reference") or "").strip()
    try:
        total = int(voucher.get("total"))
    except (TypeError, ValueError):
        return False
    return ref == reference and total == int(amount_cop)


def bold_status_to_checkout(status: str) -> str:
    normalized = (status or "").upper()
    if normalized == "APPROVED":
        return "APPROVED"
    if normalized in {"REJECTED", "FAILED", "VOIDED"}:
        return "DECLINED" if normalized != "VOIDED" else "VOIDED"
    return normalized


def verify_bold_signature(raw_body: bytes, signature: Optional[str]) -> bool:
    if not signature:
        return False
    secret = "" if settings.bold_sandbox else (settings.bold_secret_key or "").strip()
    if not settings.bold_sandbox and not secret:
        return False
    encoded = base64.b64encode(raw_body)
    expected = hmac.new(secret.encode("utf-8"), encoded, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())
