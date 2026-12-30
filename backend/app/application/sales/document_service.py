"""Cotizaciones formales y recibos de un pago que el negocio ya confirmó."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.application.billing.plan_service import QUOTES_PLAN_MESSAGE, quotes_allowed
from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
from app.application.orders.order_service import STATUS_DISPATCHED, STATUS_READY, get_order
from app.application.messaging.media_fetch_service import MediaFetchError, fetch_message_media
from app.application.sales.logo_store import delete_logo, logo_path_if_present, save_logo
from app.application.sales.pdf import pdf_filename, render_pdf
from app.application.sales.quote_files import (
    QuoteFileError,
    drop_attachment,
    drop_document_files,
    drop_pending,
    read_attachment,
    read_pending,
    store_attachment,
)
from app.application.sales.quote_profiles import QuoteError, get_profile
from app.domain.entities import Conversation, Message, Order, QuoteProfile, SalesDocument, Tenant
from app.domain.entities.enums import MessageDirection

KIND_QUOTE = "quote"
KIND_RECEIPT = "receipt"
MAX_ITEMS = 30
MAX_ATTACHMENTS = 6
_DIGITS = re.compile(r"\d+")


def business_identity(db: Session, tenant: Tenant) -> dict[str, str]:
    profile = get_or_create_tenant_profile(db, tenant.id)
    logo = logo_path_if_present(tenant.id, profile.quote_logo_path or "")
    return {
        "name": (profile.quote_name or "").strip() or (tenant.business_name or ""),
        "tagline": (profile.quote_tagline or "").strip(),
        "nit": (profile.quote_nit or "").strip(),
        "phone": (profile.quote_phone or "").strip(),
        "address": (profile.quote_address or "").strip(),
        "logo": "/api/v1/sales-documents/logo" if logo else "",
        "logo_path": logo,
    }


def public_identity(identity: dict[str, str]) -> dict[str, str]:
    return {key: value for key, value in identity.items() if key != "logo_path"}


def save_identity(
    db: Session,
    tenant: Tenant,
    *,
    name: str,
    tagline: str,
    nit: str,
    phone: str,
    address: str,
) -> dict[str, str]:
    profile = get_or_create_tenant_profile(db, tenant.id)
    profile.quote_name = name.strip()[:120]
    profile.quote_tagline = tagline.strip()[:160]
    profile.quote_nit = nit.strip()[:40]
    profile.quote_phone = phone.strip()[:40]
    profile.quote_address = address.strip()[:200]
    db.flush()
    return public_identity(business_identity(db, tenant))


def save_business_logo(db: Session, tenant: Tenant, raw: bytes) -> dict[str, str]:
    profile = get_or_create_tenant_profile(db, tenant.id)
    profile.quote_logo_path = save_logo(tenant.id, raw)
    db.flush()
    return public_identity(business_identity(db, tenant))


def clear_business_logo(db: Session, tenant: Tenant) -> dict[str, str]:
    profile = get_or_create_tenant_profile(db, tenant.id)
    delete_logo(tenant.id)
    profile.quote_logo_path = ""
    db.flush()
    return public_identity(business_identity(db, tenant))


def list_documents(db: Session, tenant_id: uuid.UUID) -> list[SalesDocument]:
    return (
        db.query(SalesDocument)
        .filter(SalesDocument.tenant_id == tenant_id)
        .order_by(SalesDocument.created_at.desc())
        .limit(200)
        .all()
    )


def get_document(db: Session, tenant_id: uuid.UUID, document_id: uuid.UUID) -> SalesDocument:
    row = (
        db.query(SalesDocument)
        .filter(SalesDocument.id == document_id, SalesDocument.tenant_id == tenant_id)
        .first()
    )
    if row is None:
        raise LookupError("Documento no encontrado")
    return row


def receipt_for_order(db: Session, tenant_id: uuid.UUID, order_id: uuid.UUID) -> Optional[SalesDocument]:
    return (
        db.query(SalesDocument)
        .filter(
            SalesDocument.tenant_id == tenant_id,
            SalesDocument.order_id == order_id,
            SalesDocument.kind == KIND_RECEIPT,
        )
        .first()
    )


def create_quote(db: Session, tenant: Tenant, payload: dict[str, Any]) -> SalesDocument:
    _require_plan(db, tenant)
    items = _clean_items(payload.get("items"))
    profile = _profile(db, tenant.id, payload.get("profile_id"))
    fields = _clean_client_fields(profile, payload.get("client_fields"))
    client = _client_name(profile, fields, payload.get("client_name"))
    conversation_id = _conversation_id(db, tenant.id, payload.get("conversation_id"))
    days = int(payload.get("valid_days") or 8)
    if days < 1 or days > 90:
        raise QuoteError("La validez va de 1 a 90 días.")
    row = SalesDocument(
        tenant_id=tenant.id,
        kind=KIND_QUOTE,
        number=_next_number(db, tenant.id, KIND_QUOTE),
        status="draft",
        conversation_id=conversation_id,
        profile_id=profile.id if profile else None,
        client_name=client[:255],
        client_phone=_client_phone(fields, payload.get("client_phone")),
        client_fields=fields,
        attachments=[],
        items=items,
        notes=str(payload.get("notes") or "").strip()[:1000],
        valid_until=date.today() + timedelta(days=days),
        total_cop=_total(items),
    )
    db.add(row)
    db.flush()
    row.attachments = _sync_attachments(db, tenant, row, profile, payload.get("attachments"), conversation_id)
    db.flush()
    return row


def update_quote(db: Session, tenant: Tenant, document_id: uuid.UUID, payload: dict[str, Any]) -> SalesDocument:
    _require_plan(db, tenant)
    row = get_document(db, tenant.id, document_id)
    if row.kind != KIND_QUOTE:
        raise QuoteError("Un recibo no se edita.")
    if "items" in payload:
        row.items = _clean_items(payload.get("items"))
        row.total_cop = _total(row.items)
    if "profile_id" in payload or "client_fields" in payload or "client_name" in payload:
        profile = _profile(db, tenant.id, payload.get("profile_id", row.profile_id))
        fields = _clean_client_fields(profile, payload.get("client_fields", row.client_fields))
        row.profile_id = profile.id if profile else None
        row.client_fields = fields
        row.client_name = _client_name(profile, fields, payload.get("client_name", row.client_name))[:255]
    if "client_phone" in payload or "client_fields" in payload:
        row.client_phone = _client_phone(row.client_fields or {}, payload.get("client_phone", row.client_phone))
    if "notes" in payload:
        row.notes = str(payload.get("notes") or "").strip()[:1000]
    if "conversation_id" in payload:
        row.conversation_id = _conversation_id(db, tenant.id, payload.get("conversation_id"))
    if payload.get("valid_days"):
        days = int(payload["valid_days"])
        if days < 1 or days > 90:
            raise QuoteError("La validez va de 1 a 90 días.")
        row.valid_until = date.today() + timedelta(days=days)
    if "attachments" in payload:
        profile = _profile(db, tenant.id, row.profile_id) if row.profile_id else None
        row.attachments = _sync_attachments(
            db, tenant, row, profile, payload.get("attachments"), row.conversation_id
        )
    elif row.profile_id:
        profile = _profile(db, tenant.id, row.profile_id)
        _require_documents(profile, row.attachments or [])
    row.status = "draft"
    db.flush()
    return row


def issue_receipt(db: Session, tenant: Tenant, order_id: uuid.UUID, *, payment_confirmed: bool) -> SalesDocument:
    existing = receipt_for_order(db, tenant.id, order_id)
    if existing is not None:
        return existing
    _require_plan(db, tenant)
    if not payment_confirmed:
        raise QuoteError("Confirma que el pago sí te llegó antes de emitir el recibo.")
    order = get_order(db, tenant.id, order_id)
    if order.status not in (STATUS_READY, STATUS_DISPATCHED):
        raise QuoteError("El recibo sale cuando el pedido ya está pagado.")
    total_cop, total_label = _order_total(order)
    row = SalesDocument(
        tenant_id=tenant.id,
        kind=KIND_RECEIPT,
        number=_next_number(db, tenant.id, KIND_RECEIPT),
        status="draft",
        conversation_id=order.conversation_id,
        order_id=order.id,
        client_name=(order.customer or order.contact_name or "Cliente")[:255],
        client_phone=(order.contact_phone or "")[:64],
        items=[{
            "name": (order.items or "Pedido")[:120],
            "qty": 1,
            "unit_price_cop": total_cop,
            "detail": (order.delivery or "")[:160],
        }],
        notes="",
        total_cop=total_cop,
        total_label=total_label,
        payment_label=(order.payment or "Pago confirmado")[:300],
    )
    db.add(row)
    db.flush()
    return row


def document_pdf(db: Session, tenant: Tenant, document_id: uuid.UUID) -> tuple[bytes, str]:
    row = get_document(db, tenant.id, document_id)
    payload = document_to_dict(row)
    if row.profile_id:
        profile = db.get(QuoteProfile, row.profile_id)
        if profile is not None:
            labels = {str(field.get("key")): str(field.get("label") or "") for field in (profile.fields or [])}
            for line in payload.get("field_lines") or []:
                if labels.get(line.get("key")):
                    line["label"] = labels[line["key"]]
    return render_pdf(payload, business_identity(db, tenant)), pdf_filename(payload)


def delete_quote(db: Session, tenant: Tenant, document_id: uuid.UUID) -> None:
    _require_plan(db, tenant)
    row = get_document(db, tenant.id, document_id)
    if row.kind != KIND_QUOTE:
        raise QuoteError("Un recibo no se borra desde aquí.")
    drop_document_files(tenant.id, row.id)
    db.delete(row)
    db.flush()


def attachment_bytes(db: Session, tenant: Tenant, document_id: uuid.UUID, attachment_id: uuid.UUID) -> tuple[bytes, str, str]:
    row = get_document(db, tenant.id, document_id)
    found = next((item for item in (row.attachments or []) if str(item.get("id")) == str(attachment_id)), None)
    if found is None:
        raise LookupError("Ese archivo no está en la cotización.")
    try:
        raw = read_attachment(tenant.id, row.id, attachment_id)
    except QuoteFileError as exc:
        raise LookupError(str(exc)) from exc
    return raw, str(found.get("mime") or "application/octet-stream"), str(found.get("filename") or "documento")


def mark_sent(db: Session, row: SalesDocument) -> None:
    row.status = "sent"
    row.sent_at = datetime.now(timezone.utc)
    db.flush()


def document_to_dict(row: SalesDocument) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "kind": row.kind,
        "number": row.number,
        "status": row.status,
        "conversation_id": str(row.conversation_id) if row.conversation_id else None,
        "order_id": str(row.order_id) if row.order_id else None,
        "client_name": row.client_name,
        "client_phone": row.client_phone,
        "profile_id": str(row.profile_id) if row.profile_id else None,
        "client_fields": row.client_fields or {},
        "field_lines": _field_lines(row),
        "attachments": [
            {
                "id": item.get("id"),
                "label": item.get("label") or "",
                "filename": item.get("filename") or "",
                "mime": item.get("mime") or "",
            }
            for item in (row.attachments or [])
        ],
        "items": row.items or [],
        "notes": row.notes or "",
        "valid_until": row.valid_until.isoformat() if row.valid_until else None,
        "total_cop": int(row.total_cop or 0),
        "total_label": row.total_label or "",
        "payment_label": row.payment_label or "",
        "sent_at": row.sent_at.isoformat() if row.sent_at else None,
        "created_at": row.created_at,
    }


def _require_plan(db: Session, tenant: Tenant) -> None:
    if not quotes_allowed(db, tenant):
        raise QuoteError(QUOTES_PLAN_MESSAGE)


def _clean_items(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise QuoteError("Agrega al menos un producto o servicio.")
    if len(raw) > MAX_ITEMS:
        raise QuoteError(f"Una cotización puede tener hasta {MAX_ITEMS} líneas.")
    items = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise QuoteError("Revisa las líneas de la cotización.")
        name = str(entry.get("name") or "").strip()
        if not name:
            raise QuoteError("Cada línea necesita un nombre.")
        try:
            qty = int(entry.get("qty") or 1)
            price = int(entry.get("unit_price_cop") or 0)
        except (TypeError, ValueError) as exc:
            raise QuoteError("La cantidad y el precio tienen que ser números.") from exc
        if qty < 1 or qty > 9999:
            raise QuoteError("La cantidad va de 1 a 9999.")
        if price < 0 or price > 999_999_999:
            raise QuoteError("Revisa el precio de una línea.")
        items.append({
            "name": name[:120],
            "qty": qty,
            "unit_price_cop": price,
            "detail": str(entry.get("detail") or "").strip()[:160],
        })
    return items


def _total(items: list[dict[str, Any]]) -> int:
    return sum(int(item["qty"]) * int(item["unit_price_cop"]) for item in items)


def _next_number(db: Session, tenant_id: uuid.UUID, kind: str) -> str:
    prefix = "REC" if kind == KIND_RECEIPT else "COT"
    year = date.today().year
    stem = f"{prefix}-{year}-"
    last = (
        db.query(SalesDocument.number)
        .filter(SalesDocument.tenant_id == tenant_id, SalesDocument.number.like(f"{stem}%"))
        .order_by(SalesDocument.number.desc())
        .first()
    )
    seq = 1
    if last and last[0].startswith(stem):
        tail = last[0][len(stem):]
        if tail.isdigit():
            seq = int(tail) + 1
    return f"{stem}{seq:04d}"


def _profile(db: Session, tenant_id: uuid.UUID, raw: Any) -> Optional[QuoteProfile]:
    if not raw:
        return None
    try:
        profile_id = raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw))
    except ValueError as exc:
        raise QuoteError("Ese cotizador no es válido.") from exc
    return get_profile(db, tenant_id, profile_id)


def _clean_client_fields(profile: Optional[QuoteProfile], raw: Any) -> dict[str, str]:
    source = raw if isinstance(raw, dict) else {}
    if profile is None:
        return {}
    cleaned: dict[str, str] = {}
    for field in profile.fields or []:
        if field.get("kind") != "text":
            continue
        value = str(source.get(field["key"]) or "").strip()[:255]
        if field.get("required") and not value:
            raise QuoteError(f"Falta {field['label']}.")
        if value:
            cleaned[field["key"]] = value
    return cleaned


def _client_name(profile: Optional[QuoteProfile], fields: dict[str, str], raw: Any) -> str:
    for key in ("razon_social", "nombre"):
        if fields.get(key):
            return fields[key]
    if profile is not None:
        for field in profile.fields or []:
            if field.get("kind") == "text" and fields.get(field["key"]):
                return fields[field["key"]]
    client = str(raw or "").strip()
    if not client:
        raise QuoteError("Escribe el nombre del cliente.")
    return client


def _client_phone(fields: dict[str, str], raw: Any) -> str:
    phone = str(raw or fields.get("telefono") or "").strip()
    return phone[:64]


def _field_lines(row: SalesDocument) -> list[dict[str, str]]:
    fields = row.client_fields or {}
    if not fields:
        return []
    labels = {
        "razon_social": "Razón social",
        "nombre": "Nombre",
        "nit": "NIT",
        "cedula": "Cédula",
        "contacto": "Contacto",
        "telefono": "Teléfono",
    }
    lines = []
    for key, value in fields.items():
        if key in {"razon_social", "nombre"}:
            continue
        lines.append({"key": key, "label": labels.get(key, key.replace("_", " ").capitalize()), "value": value})
    return lines


def _sync_attachments(
    db: Session,
    tenant: Tenant,
    row: SalesDocument,
    profile: Optional[QuoteProfile],
    raw: Any,
    conversation_id: Optional[uuid.UUID],
) -> list[dict[str, Any]]:
    wanted = raw if isinstance(raw, list) else []
    if len(wanted) > MAX_ATTACHMENTS:
        raise QuoteError(f"Una cotización puede guardar hasta {MAX_ATTACHMENTS} archivos.")
    previous = {str(item.get("id")): item for item in (row.attachments or []) if item.get("id")}
    kept: list[dict[str, Any]] = []
    keep_ids: set[str] = set()
    for entry in wanted:
        if not isinstance(entry, dict):
            raise QuoteError("Revisa los archivos de la cotización.")
        label = str(entry.get("label") or "").strip()[:60]
        if not label:
            raise QuoteError("Cada archivo necesita un nombre, como RUT o Cámara de comercio.")
        existing_id = str(entry.get("id") or "")
        if existing_id and existing_id in previous:
            item = dict(previous[existing_id])
            item["label"] = label
            kept.append(item)
            keep_ids.add(existing_id)
            continue
        raw_bytes, filename, mime, source, message_id = _attachment_source(
            db, tenant, conversation_id, entry
        )
        try:
            stored = store_attachment(tenant.id, row.id, raw_bytes, filename=filename, mime=mime)
        except QuoteFileError as exc:
            raise QuoteError(str(exc)) from exc
        stored["label"] = label
        stored["source"] = source
        if message_id:
            stored["message_id"] = message_id
        kept.append(stored)
        if entry.get("file_id"):
            try:
                drop_pending(tenant.id, uuid.UUID(str(entry["file_id"])))
            except ValueError:
                pass
    for old_id, item in previous.items():
        if old_id not in keep_ids:
            try:
                drop_attachment(tenant.id, row.id, uuid.UUID(old_id))
            except ValueError:
                pass
    _require_documents(profile, kept)
    return kept


def _attachment_source(
    db: Session,
    tenant: Tenant,
    conversation_id: Optional[uuid.UUID],
    entry: dict[str, Any],
) -> tuple[bytes, str, str, str, Optional[str]]:
    if entry.get("file_id"):
        try:
            file_id = uuid.UUID(str(entry["file_id"]))
        except ValueError as exc:
            raise QuoteError("Ese archivo no es válido.") from exc
        try:
            raw, filename, mime = read_pending(tenant.id, file_id)
        except QuoteFileError as exc:
            raise QuoteError(str(exc)) from exc
        return raw, filename, mime, "upload", None
    if not entry.get("message_id"):
        raise QuoteError("Elige el archivo del chat o súbelo.")
    if conversation_id is None:
        raise QuoteError("Elige el chat del cliente para guardar lo que mandó.")
    try:
        message_id = uuid.UUID(str(entry["message_id"]))
    except ValueError as exc:
        raise QuoteError("Ese archivo del chat no es válido.") from exc
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == tenant.id)
        .first()
    )
    message = (
        db.query(Message)
        .filter(
            Message.id == message_id,
            Message.tenant_id == tenant.id,
            Message.conversation_id == conversation_id,
            Message.direction == MessageDirection.IN.value,
        )
        .first()
    )
    if conversation is None or message is None:
        raise QuoteError("Ese archivo no está en el chat del cliente.")
    try:
        media = fetch_message_media(db, tenant_id=tenant.id, conversation=conversation, message=message)
    except MediaFetchError as exc:
        raise QuoteError("No pude guardar ese archivo del chat. Súbelo otra vez.") from exc
    import base64

    raw = base64.b64decode(media.get("base64") or "")
    filename = str(entry.get("filename") or media_caption_name(message.body) or "documento")
    return raw, filename, str(media.get("mimetype") or ""), "chat", str(message.id)


def media_caption_name(body: str) -> str:
    from app.application.messaging.message_service import media_caption

    caption = media_caption(body or "")
    return caption[:80]


def _require_documents(profile: Optional[QuoteProfile], attachments: list[dict[str, Any]]) -> None:
    if profile is None:
        return
    labels = {str(item.get("label") or "").strip().lower() for item in attachments}
    for field in profile.fields or []:
        if field.get("kind") != "document" or not field.get("required"):
            continue
        wanted = {str(field.get("label") or "").strip().lower(), str(field.get("key") or "").strip().lower()}
        if labels.isdisjoint(wanted):
            raise QuoteError(f"Falta el archivo: {field['label']}.")


def _conversation_id(db: Session, tenant_id: uuid.UUID, raw: Any) -> Optional[uuid.UUID]:
    if not raw:
        return None
    try:
        conversation_id = uuid.UUID(str(raw))
    except ValueError as exc:
        raise QuoteError("Ese chat no es válido.") from exc
    found = (
        db.query(Conversation.id)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == tenant_id)
        .first()
    )
    if found is None:
        raise QuoteError("Ese chat no está en tu lista.")
    return conversation_id


def _order_total(order: Order) -> tuple[int, str]:
    label = (order.total or "").strip()
    digits = "".join(_DIGITS.findall(label))
    if digits and len(digits) <= 9:
        return int(digits), label[:300]
    return 0, label[:300]
