"""Etapa del cliente en el chat: frío (sin marcar), interesado, pagó, o no le interesa.

Quien ya pagó sale de Interesados. Si vuelve a cotizar o arma un pedido nuevo, queda
interesado otra vez. Un «gracias» o una pregunta por el envío no reabre la venta.
"""

from __future__ import annotations

import uuid
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from app.application.ai.ai_qualify_service import starts_new_sale
from app.application.orders.order_service import STATUS_CANCELLED, STATUS_DISPATCHED, STATUS_PENDING, STATUS_READY
from app.domain.entities import Conversation, Order
from app.domain.entities.enums import ConversationInterest

PAID_ORDER_STATUSES = (STATUS_READY, STATUS_DISPATCHED)


def mark_paid(conversation: Conversation) -> bool:
    if conversation.interest_status == ConversationInterest.PAID.value:
        return False
    conversation.interest_status = ConversationInterest.PAID.value
    return True


def reopen_if_paid(conversation: Conversation) -> bool:
    if conversation.interest_status != ConversationInterest.PAID.value:
        return False
    conversation.interest_status = ConversationInterest.INTERESTED.value
    return True


def note_inbound_interest(conversation: Conversation, text: str) -> bool:
    """El cliente escribió. Si ya había pagado y vuelve a cotizar, otra vez interesado."""
    if conversation.interest_status != ConversationInterest.PAID.value:
        return False
    if not starts_new_sale(text):
        return False
    return reopen_if_paid(conversation)


def _current_order(orders: list[Order]) -> Optional[Order]:
    """Un pedido abierto manda sobre uno ya cerrado: si volvió a pedir, el ciclo es nuevo."""
    live = [order for order in orders if order.status != STATUS_CANCELLED]
    if not live:
        return None
    pending = [order for order in live if order.status == STATUS_PENDING]
    pool = pending or live
    return max(pool, key=lambda order: (order.created_at, order.updated_at or order.created_at))


def _newest_order(db: Session, conversation_id: uuid.UUID) -> Optional[Order]:
    orders = (
        db.query(Order)
        .filter(Order.conversation_id == conversation_id, Order.status != STATUS_CANCELLED)
        .all()
    )
    return _current_order(orders)


def settle_from_orders(db: Session, conversation: Conversation, text: str = "") -> bool:
    """El pedido manda la etapa cuando la venta ya se cerró o cuando empieza otra."""
    if conversation.interest_status == ConversationInterest.NOT_INTERESTED.value:
        return False
    order = _newest_order(db, conversation.id)
    if order is None:
        return False
    if order.status == STATUS_PENDING:
        return reopen_if_paid(conversation)
    if order.status not in PAID_ORDER_STATUSES:
        return False
    if starts_new_sale(text):
        if conversation.interest_status == ConversationInterest.PAID.value:
            return reopen_if_paid(conversation)
        if conversation.interest_status != ConversationInterest.INTERESTED.value:
            conversation.interest_status = ConversationInterest.INTERESTED.value
            return True
        return False
    return mark_paid(conversation)


def _wrote_new_sale_after(db: Session, conversation_id: uuid.UUID, paid_at) -> bool:
    from app.domain.entities import Message
    from app.domain.entities.enums import MessageDirection

    rows = (
        db.query(Message.body, Message.transcript)
        .filter(
            Message.conversation_id == conversation_id,
            Message.direction == MessageDirection.IN.value,
            Message.created_at > paid_at,
        )
        .all()
    )
    return any(starts_new_sale(" ".join(part for part in (body, transcript) if part)) for body, transcript in rows)


def sync_paid_conversations(db: Session, conversations: Iterable[Conversation]) -> bool:
    """Al abrir la lista, quien ya pagó y no volvió a cotizar deja de verse como interesado."""
    rows = list(conversations)
    if not rows:
        return False
    ids = [row.id for row in rows]
    orders = (
        db.query(Order)
        .filter(Order.conversation_id.in_(ids), Order.status != STATUS_CANCELLED)
        .all()
    )
    grouped: dict[uuid.UUID, list[Order]] = {}
    for order in orders:
        if order.conversation_id is not None:
            grouped.setdefault(order.conversation_id, []).append(order)
    newest = {conversation_id: _current_order(rows) for conversation_id, rows in grouped.items()}
    changed = False
    for conversation in rows:
        order = newest.get(conversation.id)
        if order is None:
            continue
        if order.status == STATUS_PENDING and reopen_if_paid(conversation):
            changed = True
            continue
        if order.status not in PAID_ORDER_STATUSES:
            continue
        if conversation.interest_status == ConversationInterest.NOT_INTERESTED.value:
            continue
        if conversation.interest_status == ConversationInterest.PAID.value:
            continue
        if conversation.interest_status == ConversationInterest.INTERESTED.value:
            paid_at = order.updated_at or order.created_at
            if paid_at is not None and _wrote_new_sale_after(db, conversation.id, paid_at):
                continue
        if mark_paid(conversation):
            changed = True
    return changed


def release_paid_if_order_reopened(db: Session, conversation: Conversation) -> bool:
    """Si el dueño cancela o devuelve el pedido a «esperando pago», el chat vuelve a interesado."""
    if conversation.interest_status != ConversationInterest.PAID.value:
        return False
    order = _newest_order(db, conversation.id)
    if order is not None and order.status in PAID_ORDER_STATUSES:
        return False
    conversation.interest_status = ConversationInterest.INTERESTED.value
    return True
