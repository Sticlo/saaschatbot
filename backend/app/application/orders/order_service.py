"""Los pedidos que cierra la IA, para que el dueño solo despache: esperando pago, listo para
despachar y despachado. La IA repite el pedido en cada respuesta: se actualiza el mismo, no se duplica."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.application.ai.ai_shortcut_service import OrderSummary
from app.domain.entities import Conversation, Order, Tenant

log = logging.getLogger(__name__)

STATUS_PENDING = "pending"
STATUS_READY = "ready"
STATUS_DISPATCHED = "dispatched"
STATUS_CANCELLED = "cancelled"
STATUSES = (STATUS_PENDING, STATUS_READY, STATUS_DISPATCHED, STATUS_CANCELLED)
OPEN_STATUSES = (STATUS_PENDING, STATUS_READY)
STATUS_LABELS = {
    STATUS_PENDING: "esperando el pago",
    STATUS_READY: "pagado, listo para despachar",
    STATUS_DISPATCHED: "despachado",
    STATUS_CANCELLED: "cancelado",
}
# Tras despachar, la IA puede seguir repitiendo el mismo pedido en sus respuestas.
REPEAT_WINDOW = timedelta(days=3)
DISPATCHED_SHOWN = timedelta(days=30)
_CASH_ON_DELIVERY_RE = re.compile(
    r"contra\s*-?\s*entrega|al recibir|cuando (le|me|te) llegue|pago en (el )?(local|tienda)|paga(rá)? al recoger",
    re.IGNORECASE,
)


class OrderError(ValueError):
    pass


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w$]+", " ", (text or "").lower()).split())


def is_cash_on_delivery(payment: str) -> bool:
    return bool(_CASH_ON_DELIVERY_RE.search(payment or ""))


def record_ai_order(db: Session, tenant: Tenant, conversation: Conversation, summary: OrderSummary) -> Optional[Order]:
    """Crea o actualiza el pedido abierto del chat. None si es el eco de uno ya cerrado."""
    latest = (
        db.query(Order)
        .filter(Order.tenant_id == tenant.id, Order.conversation_id == conversation.id)
        .order_by(Order.created_at.desc())
        .first()
    )
    now = datetime.now(timezone.utc)
    if latest is not None and latest.status not in OPEN_STATUSES:
        if _norm(latest.items) == _norm(summary.items) and now - latest.created_at < REPEAT_WINDOW:
            return None
        latest = None

    order = latest
    if order is None:
        order = Order(
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            contact_name=conversation.contact_name or "",
            contact_phone=conversation.contact_phone or "",
            items=summary.items,
            status=STATUS_PENDING,
        )
        db.add(order)
    order.items = summary.items
    for field in ("total", "customer", "delivery", "payment"):
        value = getattr(summary, field)
        if value:
            setattr(order, field, value)
    _apply_invoice_data(order, summary)
    if summary.paid:
        order.payment_proof = True
    if order.status == STATUS_PENDING and (order.payment_proof or is_cash_on_delivery(order.payment)):
        order.status = STATUS_READY
    db.flush()
    from app.application.conversations.client_stage import settle_from_orders

    settle_from_orders(db, conversation)
    return order


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ID_DIGITS = re.compile(r"\D+")


def _invoice_id_type(value: str) -> str:
    text = (value or "").strip().lower()
    if text in {"31", "nit"}:
        return "31"
    if text in {"13", "cc", "cedula", "cédula"}:
        return "13"
    return ""


def _apply_invoice_data(order: Order, summary: OrderSummary) -> None:
    if summary.invoice_requested:
        order.invoice_requested = True
    id_type = _invoice_id_type(summary.invoice_id_type)
    if id_type:
        order.invoice_id_type = id_type
    number = _ID_DIGITS.sub("", summary.invoice_number or "")[:32]
    if number:
        order.invoice_number = number
        order.invoice_requested = True
    name = " ".join((summary.invoice_name or "").split())[:160]
    if name:
        order.invoice_name = name
        order.invoice_requested = True
    email = (summary.invoice_email or "").strip()[:180]
    if email and _EMAIL_RE.match(email):
        order.invoice_email = email


def save_invoice_data(order: Order, data: dict) -> Order:
    """La persona completa o corrige la ficha. Esto no emite la factura."""
    if order.status not in (STATUS_READY, STATUS_DISPATCHED):
        raise OrderError("La ficha para facturar queda lista cuando el pedido ya está pagado.")
    if "invoice_id_type" in data:
        order.invoice_id_type = _invoice_id_type(str(data.get("invoice_id_type") or ""))
    if "invoice_number" in data:
        order.invoice_number = _ID_DIGITS.sub("", str(data.get("invoice_number") or ""))[:32]
    if "invoice_name" in data:
        order.invoice_name = " ".join(str(data.get("invoice_name") or "").split())[:160]
    if "invoice_email" in data:
        email = str(data.get("invoice_email") or "").strip()[:180]
        if email and not _EMAIL_RE.match(email):
            raise OrderError("Ese correo no se ve bien. Revísalo o déjalo vacío.")
        order.invoice_email = email
    if data.get("invoice_requested") is True or order.invoice_number or order.invoice_name:
        order.invoice_requested = True
    if data.get("invoice_done") is True:
        if not order.invoice_number or not (order.invoice_name or order.customer or order.contact_name):
            raise OrderError("Antes de marcarla facturada, deja el nombre y la cédula o el NIT.")
        order.invoice_done = True
        order.invoice_requested = True
    elif data.get("invoice_done") is False:
        order.invoice_done = False
    return order


def get_order(db: Session, tenant_id: uuid.UUID, order_id: uuid.UUID) -> Order:
    order = db.query(Order).filter(Order.tenant_id == tenant_id, Order.id == order_id).first()
    if order is None:
        raise LookupError("Pedido no encontrado")
    return order


def list_orders(db: Session, tenant_id: uuid.UUID) -> list[Order]:
    """Los abiertos y lo despachado o cancelado del último mes."""
    since = datetime.now(timezone.utc) - DISPATCHED_SHOWN
    return (
        db.query(Order)
        .filter(
            Order.tenant_id == tenant_id,
            (Order.status.in_(OPEN_STATUSES)) | (Order.updated_at >= since),
        )
        .order_by(Order.created_at.desc())
        .limit(300)
        .all()
    )


def dispatch_message(order: Order) -> str:
    name = (order.customer or order.contact_name or "").split(" ")[0]
    if name.startswith("+"):
        name = ""
    text = f"¡Hola{' ' + name if name else ''}! Tu pedido ya va en camino: {order.items}."
    if order.tracking:
        text += f" Número de guía: {order.tracking}."
    return text + " Cualquier cosa me escribes por aquí."


def set_status(
    db: Session,
    tenant: Tenant,
    order: Order,
    status: str,
    *,
    tracking: str = "",
    notify_customer: bool = True,
) -> bool:
    """Cambia el estado. Al despachar le avisa al cliente por WhatsApp. True si se le avisó."""
    if status not in STATUSES:
        raise OrderError("Estado inválido")
    order.status = status
    if tracking.strip():
        order.tracking = tracking.strip()[:120]
    if status != STATUS_DISPATCHED:
        order.dispatched_at = None
        db.flush()
        _sync_chat_with_order(db, order)
        return False
    order.dispatched_at = datetime.now(timezone.utc)
    db.flush()
    _sync_chat_with_order(db, order)
    if not notify_customer or order.conversation_id is None:
        return False
    return _notify_dispatched(db, tenant, order)


def _sync_chat_with_order(db: Session, order: Order) -> None:
    if order.conversation_id is None:
        return
    conversation = db.get(Conversation, order.conversation_id)
    if conversation is None:
        return
    from app.application.conversations.client_stage import release_paid_if_order_reopened, settle_from_orders

    if order.status in (STATUS_READY, STATUS_DISPATCHED):
        settle_from_orders(db, conversation)
        return
    release_paid_if_order_reopened(db, conversation)
    # Si queda una compra anterior pagada, el chat vuelve a «pagó».
    settle_from_orders(db, conversation)


def _notify_dispatched(db: Session, tenant: Tenant, order: Order) -> bool:
    from app.application.whatsapp.messaging_policy import KIND_UTILITY
    from app.application.whatsapp.whatsapp_service import send_text_message
    from app.domain.entities.enums import MessageSource

    conversation = db.get(Conversation, order.conversation_id)
    session = tenant.whatsapp_session
    if conversation is None or session is None:
        return False
    try:
        # Como la IA: si saliera como mensaje del dueño, la IA se apartaría del chat.
        send_text_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            text=dispatch_message(order),
            source=MessageSource.BOT.value,
            kind=KIND_UTILITY,
        )
    except Exception:
        log.warning("No se pudo avisar el despacho order=%s", order.id, exc_info=True)
        return False
    return True


def orders_prompt_block(db: Session, conversation_id: uuid.UUID) -> str:
    """Para que la IA sepa qué pasó con lo que el cliente compró si pregunta «¿ya lo enviaron?»."""
    rows = (
        db.query(Order)
        .filter(Order.conversation_id == conversation_id, Order.status != STATUS_CANCELLED)
        .order_by(Order.created_at.desc())
        .limit(3)
        .all()
    )
    lines: list[str] = []
    for row in rows:
        line = f"- {row.items}: {STATUS_LABELS.get(row.status, row.status)}"
        if row.status == STATUS_READY and row.payment_proof:
            line = f"- {row.items}: llegó el comprobante; el negocio lo revisa y lo despacha"
        if row.tracking:
            line += f" (guía {row.tracking})"
        lines.append(line)
    if not lines:
        return ""
    return (
        "\n\nPedidos de este cliente (el más reciente primero). Si pregunta por su pedido, respóndele "
        "con esto; no prometas fechas de entrega que no estén aquí:\n" + "\n".join(lines)
    )


def has_recent_purchase(db: Session, conversation_id: uuid.UUID, since: datetime) -> bool:
    return (
        db.query(Order.id)
        .filter(
            Order.conversation_id == conversation_id,
            Order.status.in_((STATUS_READY, STATUS_DISPATCHED)),
            Order.updated_at >= since,
        )
        .first()
        is not None
    )


def order_to_dict(order: Order) -> dict:
    return {
        "id": str(order.id),
        "conversation_id": str(order.conversation_id) if order.conversation_id else None,
        "contact_name": order.contact_name,
        "contact_phone": order.contact_phone,
        "items": order.items,
        "total": order.total,
        "customer": order.customer,
        "delivery": order.delivery,
        "payment": order.payment,
        "payment_proof": order.payment_proof,
        "invoice_requested": bool(order.invoice_requested),
        "invoice_id_type": order.invoice_id_type or "",
        "invoice_number": order.invoice_number or "",
        "invoice_name": order.invoice_name or "",
        "invoice_email": order.invoice_email or "",
        "invoice_done": bool(order.invoice_done),
        "status": order.status,
        "tracking": order.tracking,
        "dispatched_at": order.dispatched_at.isoformat() if order.dispatched_at else None,
        "mail_notice_sent_at": order.mail_notice_sent_at.isoformat() if order.mail_notice_sent_at else None,
        "created_at": order.created_at.isoformat() if order.created_at else None,
    }
