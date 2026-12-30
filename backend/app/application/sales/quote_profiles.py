"""Cotizadores que el negocio arma y guarda."""

from __future__ import annotations

import re
import uuid
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.application.billing.plan_service import QUOTES_PLAN_MESSAGE, quotes_allowed
from app.application.messaging.message_service import _detect_media_type_from_body, media_caption
class QuoteError(ValueError):
    pass
from app.domain.entities import Conversation, Message, QuoteProfile, Tenant
from app.domain.entities.enums import MessageDirection

MAX_PROFILES = 8
MAX_FIELDS = 12
MAX_PRICE_LINES = 40
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_NIT = re.compile(r"\b(\d{3}[.\s]?\d{3}[.\s]?\d{3}[-\s]?\d)\b")
_CEDULA = re.compile(r"(?:c\.?\s*c\.?|c[eé]dula)\s*[:.]?\s*(\d{6,10})", re.IGNORECASE)
_RAZON = re.compile(r"(?:raz[oó]n social|empresa)\s*[:.]?\s*([A-Za-zÁÉÍÓÚáéíóúñÑ0-9 .,&-]{3,80})", re.IGNORECASE)

STARTERS = (
    {
        "name": "Precio de lista",
        "pricing": "inventory",
        "use_chat": True,
        "notes": "",
        "price_lines": [],
        "fields": [
            {"key": "nombre", "label": "Nombre del cliente", "kind": "text", "required": True},
        ],
    },
    {
        "name": "Persona jurídica",
        "pricing": "inventory",
        "use_chat": True,
        "notes": "Esta propuesta queda sujeta a la documentación de la empresa.",
        "price_lines": [],
        "fields": [
            {"key": "razon_social", "label": "Razón social", "kind": "text", "required": True},
            {"key": "nit", "label": "NIT", "kind": "text", "required": True},
            {"key": "contacto", "label": "Persona de contacto", "kind": "text", "required": False},
            {"key": "rut", "label": "RUT", "kind": "document", "required": True},
            {"key": "camara", "label": "Cámara de comercio", "kind": "document", "required": True},
        ],
    },
)


def _require_plan(db: Session, tenant: Tenant) -> None:
    if not quotes_allowed(db, tenant):
        raise QuoteError(QUOTES_PLAN_MESSAGE)


def profile_to_dict(row: QuoteProfile) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "name": row.name,
        "pricing": row.pricing,
        "fields": row.fields or [],
        "price_lines": row.price_lines or [],
        "notes": row.notes or "",
        "use_chat": bool(row.use_chat),
    }


def ensure_starters(db: Session, tenant: Tenant) -> list[QuoteProfile]:
    rows = (
        db.query(QuoteProfile)
        .filter(QuoteProfile.tenant_id == tenant.id)
        .order_by(QuoteProfile.created_at.asc())
        .all()
    )
    if rows or not quotes_allowed(db, tenant):
        return rows
    for starter in STARTERS:
        db.add(
            QuoteProfile(
                tenant_id=tenant.id,
                name=starter["name"],
                pricing=starter["pricing"],
                fields=starter["fields"],
                price_lines=starter["price_lines"],
                notes=starter["notes"],
                use_chat=starter["use_chat"],
            )
        )
    db.flush()
    return (
        db.query(QuoteProfile)
        .filter(QuoteProfile.tenant_id == tenant.id)
        .order_by(QuoteProfile.created_at.asc())
        .all()
    )


def get_profile(db: Session, tenant_id: uuid.UUID, profile_id: uuid.UUID) -> QuoteProfile:
    row = (
        db.query(QuoteProfile)
        .filter(QuoteProfile.id == profile_id, QuoteProfile.tenant_id == tenant_id)
        .first()
    )
    if row is None:
        raise LookupError("Ese cotizador no está guardado.")
    return row


def save_profile(db: Session, tenant: Tenant, payload: dict[str, Any], profile_id: Optional[uuid.UUID] = None) -> QuoteProfile:
    _require_plan(db, tenant)
    name = str(payload.get("name") or "").strip()
    if not name:
        raise QuoteError("Ponle un nombre a este cotizador.")
    pricing = str(payload.get("pricing") or "inventory").strip()
    if pricing not in {"inventory", "table"}:
        raise QuoteError("Elige si los precios salen del inventario o de tu tabla.")
    fields = _clean_fields(payload.get("fields"))
    price_lines = _clean_price_lines(payload.get("price_lines")) if pricing == "table" else []
    if pricing == "table" and not price_lines:
        raise QuoteError("Agrega al menos un precio a la tabla.")
    notes = str(payload.get("notes") or "").strip()[:1000]
    use_chat = bool(payload.get("use_chat", True))
    if profile_id is None:
        count = db.query(QuoteProfile).filter(QuoteProfile.tenant_id == tenant.id).count()
        if count >= MAX_PROFILES:
            raise QuoteError(f"Puedes guardar hasta {MAX_PROFILES} cotizadores.")
        row = QuoteProfile(tenant_id=tenant.id)
        db.add(row)
    else:
        row = get_profile(db, tenant.id, profile_id)
    row.name = name[:80]
    row.pricing = pricing
    row.fields = fields
    row.price_lines = price_lines
    row.notes = notes
    row.use_chat = use_chat
    db.flush()
    return row


def delete_profile(db: Session, tenant: Tenant, profile_id: uuid.UUID) -> None:
    _require_plan(db, tenant)
    row = get_profile(db, tenant.id, profile_id)
    left = db.query(QuoteProfile).filter(QuoteProfile.tenant_id == tenant.id).count()
    if left <= 1:
        raise QuoteError("Deja al menos un cotizador guardado.")
    db.delete(row)
    db.flush()


def chat_materials(db: Session, tenant: Tenant, conversation_id: uuid.UUID) -> dict[str, Any]:
    _require_plan(db, tenant)
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == tenant.id)
        .first()
    )
    if conversation is None:
        raise LookupError("Ese chat no está en tu lista.")
    messages = (
        db.query(Message)
        .filter(Message.conversation_id == conversation.id, Message.direction == MessageDirection.IN.value)
        .order_by(Message.created_at.desc())
        .limit(80)
        .all()
    )
    files = []
    texts: list[str] = []
    for message in messages:
        media = _detect_media_type_from_body(message.body or "")
        if media in {"image", "document"} and message.evolution_message_id:
            caption = media_caption(message.body or "")
            files.append({
                "message_id": str(message.id),
                "kind": media,
                "label": _guess_label(caption, media),
                "caption": caption[:160],
                "created_at": message.created_at.isoformat() if message.created_at else None,
            })
        elif not media and (message.body or "").strip():
            texts.append(message.body.strip())
        if message.transcript:
            texts.append(message.transcript)
    blob = "\n".join(reversed(texts[-40:]))
    suggested = {
        "nombre": (conversation.contact_name or "").strip(),
        "telefono": (conversation.contact_phone or "").strip(),
        "nit": _first(_NIT, blob),
        "cedula": _first(_CEDULA, blob),
        "razon_social": _first(_RAZON, blob),
    }
    return {
        "conversation_id": str(conversation.id),
        "contact_name": conversation.contact_name or "",
        "contact_phone": conversation.contact_phone or "",
        "suggested": {key: value for key, value in suggested.items() if value},
        "files": files[:12],
    }


def _guess_label(caption: str, media: str) -> str:
    text = (caption or "").lower()
    if "rut" in text:
        return "RUT"
    if "camara" in text or "cámara" in text or "comercio" in text:
        return "Cámara de comercio"
    if caption:
        return caption[:60]
    return "Foto del cliente" if media == "image" else "Documento del cliente"


def _first(pattern: re.Pattern[str], text: str) -> str:
    found = pattern.search(text or "")
    return found.group(1).strip() if found else ""


def _clean_fields(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise QuoteError("Dile a este cotizador qué datos necesita.")
    if len(raw) > MAX_FIELDS:
        raise QuoteError(f"Un cotizador puede pedir hasta {MAX_FIELDS} datos.")
    fields = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise QuoteError("Revisa los datos de este cotizador.")
        label = str(entry.get("label") or "").strip()
        if not label:
            raise QuoteError("Cada dato necesita un nombre.")
        key = str(entry.get("key") or "").strip().lower() or _slug(label)
        if not _KEY.match(key):
            raise QuoteError("Revisa el nombre de un dato.")
        if key in seen:
            raise QuoteError("Hay un dato repetido.")
        seen.add(key)
        kind = str(entry.get("kind") or "text").strip()
        if kind not in {"text", "document"}:
            raise QuoteError("Un dato es texto o un archivo.")
        fields.append({
            "key": key,
            "label": label[:60],
            "kind": kind,
            "required": bool(entry.get("required")),
        })
    if not any(field["kind"] == "text" for field in fields):
        raise QuoteError("Pide al menos un dato escrito, como el nombre o la razón social.")
    return fields


def _clean_price_lines(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    if len(raw) > MAX_PRICE_LINES:
        raise QuoteError(f"La tabla puede tener hasta {MAX_PRICE_LINES} precios.")
    lines = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise QuoteError("Revisa la tabla de precios.")
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        try:
            price = int(entry.get("unit_price_cop") or 0)
        except (TypeError, ValueError) as exc:
            raise QuoteError("El precio de la tabla tiene que ser un número.") from exc
        if price < 0 or price > 999_999_999:
            raise QuoteError("Revisa un precio de la tabla.")
        lines.append({"name": name[:120], "unit_price_cop": price})
    return lines


def _slug(label: str) -> str:
    raw = (
        label.lower()
        .replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
        .replace("ñ", "n")
    )
    slug = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    if not slug or not slug[0].isalpha():
        slug = f"dato_{slug}" if slug else "dato"
    return slug[:40]
