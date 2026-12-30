"""Arma un cotizador a partir de la foto o el PDF de una tabla de precios."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from app.application.sales.quote_files import MAX_FILE_BYTES
from app.application.sales.quote_profiles import MAX_PRICE_LINES, QuoteError
from app.infrastructure.ai import gemini_client

_THOUSANDS = re.compile(r"^\d{1,3}(?:\.\d{3})+$")


def draft_from_photo(raw: bytes, *, mime: str = "") -> dict[str, Any]:
    if not raw:
        raise QuoteError("Sube la foto o el PDF de tu tabla de precios.")
    if len(raw) > MAX_FILE_BYTES:
        raise QuoteError("El archivo puede pesar hasta 8 MB.")
    kind = _photo_kind(raw)
    if not kind:
        raise QuoteError("Sube una foto JPG, PNG o WEBP, o un PDF de la tabla.")
    if not gemini_client.is_configured():
        raise QuoteError("Ahora no se puede leer la tabla. Inténtalo en un momento.")
    try:
        text = gemini_client.read_quote_table(base64.b64encode(raw).decode(), kind)
    except gemini_client.GeminiError as exc:
        raise QuoteError("No pude leer esa tabla. Prueba con una foto más clara.") from exc
    return parse_photo_draft(text)


def _photo_kind(raw: bytes) -> str:
    if raw.startswith(b"%PDF"):
        return "application/pdf"
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return ""


def parse_photo_draft(text: str) -> dict[str, Any]:
    data = _load_json(text)
    lines = []
    seen: set[str] = set()
    for entry in data.get("price_lines") or []:
        if not isinstance(entry, dict):
            continue
        name = " ".join(str(entry.get("name") or "").split())[:120]
        price = _price(entry.get("unit_price_cop"))
        if not name or price <= 0:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append({"name": name, "unit_price_cop": price})
        if len(lines) >= MAX_PRICE_LINES:
            break
    if not lines:
        raise QuoteError("No encontré precios en esa foto. Prueba con una foto más clara de la tabla.")
    name = " ".join(str(data.get("name") or "").split())[:80] or "Mi tabla de precios"
    notes = " ".join(str(data.get("notes") or "").split())[:1000]
    return {
        "name": name,
        "pricing": "table",
        "use_chat": True,
        "notes": notes,
        "price_lines": lines,
        "fields": [{"key": "nombre", "label": "Nombre del cliente", "kind": "text", "required": True}],
    }


def _load_json(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?", "", raw).removesuffix("```").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise QuoteError("No pude leer esa tabla. Prueba con una foto más clara.") from exc
    if not isinstance(data, dict):
        raise QuoteError("No pude leer esa tabla. Prueba con una foto más clara.")
    return data


def _price(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if 0 < value <= 999_999_999 else 0
    if isinstance(value, float):
        number = int(round(value))
        return number if 0 < number <= 999_999_999 else 0
    raw = str(value or "").strip().replace("$", "").replace(" ", "")
    if not raw:
        return 0
    if _THOUSANDS.match(raw):
        raw = raw.replace(".", "")
    elif "," in raw and "." in raw:
        raw = raw.replace(".", "").split(",", 1)[0]
    elif raw.count(",") == 1 and len(raw.split(",", 1)[1]) <= 2:
        raw = raw.split(",", 1)[0]
    else:
        raw = raw.replace(".", "").replace(",", "")
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return 0
    number = int(digits)
    return number if 0 < number <= 999_999_999 else 0
