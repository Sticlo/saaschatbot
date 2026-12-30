"""Frío, interesado y pagó: quien ya pagó vuelve a interesado si cotiza otra vez."""
from __future__ import annotations

from tests.conftest import requires_db
from tests.test_orders import _summary, _tenant_and_chat
from tests.test_phase1 import _register


def test_a_receipt_does_not_start_a_new_sale():
    from app.application.ai.ai_qualify_service import starts_new_sale

    assert starts_new_sale("aquí está el comprobante de pago") is False
    assert starts_new_sale("ya pagué, gracias") is False
    assert starts_new_sale("gracias, ¿ya lo enviaron?") is False
    assert starts_new_sale("quiero cotizar otro evento") is True
    assert starts_new_sale("¿cuánto vale el paquete grande?") is True
    assert starts_new_sale("me interesa el otro modelo") is True


@requires_db
def test_paying_moves_the_chat_out_of_interested_and_a_new_quote_brings_it_back():
    from app.application.conversations.client_stage import note_inbound_interest, settle_from_orders
    from app.application.orders.order_service import record_ai_order
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        tenant, chat = _tenant_and_chat(db)
        chat.interest_status = "interested"
        record_ai_order(db, tenant, chat, _summary())
        assert chat.interest_status == "interested"

        record_ai_order(db, tenant, chat, _summary(paid=True))
        assert chat.interest_status == "paid"

        assert note_inbound_interest(chat, "gracias, ya me llegó") is False
        assert chat.interest_status == "paid"

        assert note_inbound_interest(chat, "quiero cotizar otro pedido") is True
        assert chat.interest_status == "interested"
        # El pedido viejo sigue pagado: no lo devuelve a «pagó» si el mensaje es otra cotización.
        settle_from_orders(db, chat, "quiero cotizar otro pedido")
        assert chat.interest_status == "interested"
        db.rollback()


@requires_db
def test_a_new_order_after_paying_reopens_interest():
    from app.application.orders.order_service import record_ai_order, set_status
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        tenant, chat = _tenant_and_chat(db)
        order = record_ai_order(db, tenant, chat, _summary(paid=True))
        assert chat.interest_status == "paid"
        set_status(db, tenant, order, "dispatched", notify_customer=False)
        assert chat.interest_status == "paid"

        second = record_ai_order(db, tenant, chat, _summary("1 gorra blanca", total="$35.000"))
        assert second is not None and second.status == "pending"
        assert chat.interest_status == "interested"

        set_status(db, tenant, second, "cancelled", notify_customer=False)
        # El pedido anterior sigue despachado: cancelar el nuevo no borra que ya pagó.
        assert chat.interest_status == "paid"
        db.rollback()


@requires_db
def test_owner_can_mark_paid_without_turning_the_ai_off(client):
    import uuid

    from app.domain.entities import Conversation
    from app.infrastructure.persistence.database import SessionLocal

    auth = _register(client)
    headers = {"Authorization": f"Bearer {auth['access_token']}"}
    with SessionLocal() as db:
        conversation = Conversation(
            tenant_id=uuid.UUID(auth["tenant_id"]),
            contact_phone=f"+57300{uuid.uuid4().int % 10_000_000:07d}",
            contact_name="Cliente",
            whatsapp_connection_id=uuid.uuid4(),
            ai_active=True,
            mode="auto",
        )
        db.add(conversation)
        db.commit()
        conversation_id = conversation.id

    marked = client.patch(
        f"/api/v1/conversations/{conversation_id}/interest",
        json={"interest_status": "paid"},
        headers=headers,
    )
    assert marked.status_code == 200, marked.text
    assert marked.json()["interest_status"] == "paid"
    assert marked.json()["ai_active"] is True
    assert marked.json()["mode"] == "auto"
