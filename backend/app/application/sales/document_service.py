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
from app.application.sales.logo_store import delete_logo, logo_path_if_present, save_logo
from app.application.sales.pdf import pdf_filename, render_pdf
from app.domain.entities import Conversation, Order, SalesDocument, Tenant

KIND_QUOTE = "quote"
KIND_RECEIPT = "receipt"
MAX_ITEMS = 30
_DIGITS = re.compile(r"\d+")


class QuoteError(ValueError):
    pass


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
    client = str(payload.get("client_name") or "").strip()
    if not client:
        raise QuoteError("Escribe el nombre del cliente.")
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
        client_name=client[:255],
        client_phone=str(payload.get("client_phone") or "").strip()[:64],
        items=items,
        notes=str(payload.get("notes") or "").strip()[:1000],
        valid_until=date.today() + timedelta(days=days),
        total_cop=_total(items),
    )
    db.add(row)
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
    if "client_name" in payload:
        client = str(payload.get("client_name") or "").strip()
        if not client:
            raise QuoteError("Escribe el nombre del cliente.")
        row.client_name = client[:255]
    if "client_phone" in payload:
        row.client_phone = str(payload.get("client_phone") or "").strip()[:64]
    if "notes" in payload:
        row.notes = str(payload.get("notes") or "").strip()[:1000]
    if "conversation_id" in payload:
        row.conversation_id = _conversation_id(db, tenant.id, payload.get("conversation_id"))
    if payload.get("valid_days"):
        days = int(payload["valid_days"])
        if days < 1 or days > 90:
            raise QuoteError("La validez va de 1 a 90 días.")
        row.valid_until = date.today() + timedelta(days=days)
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
    return render_pdf(payload, business_identity(db, tenant)), pdf_filename(payload)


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
