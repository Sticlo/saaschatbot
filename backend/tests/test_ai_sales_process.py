"""El cierre usa lo que ya tiene a favor cada negocio, sin cambiarle sus reglas."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

from app.application.ai.ai_conversation_service import SALES_PLAYBOOK, generate_qualify_reply
from app.application.ai.ai_sales_process import (
    STEP_CONFIRM,
    STEP_DATA,
    STEP_HOOK,
    STEP_OFFER,
    STEP_PRECLOSE,
    business_close_advantages,
    business_close_brief,
    business_close_rules,
    infer_sales_step,
    sales_reply_problem,
    sales_step_block,
)


def _msg(direction: str, body: str):
    return SimpleNamespace(direction=direction, body=body, transcript=None)


def test_every_business_walks_the_same_steps():
    assert "lo que este negocio ya tiene a favor" in SALES_PLAYBOOK
    assert "prueba social" in sales_step_block(STEP_OFFER)
    assert infer_sales_step([]) == STEP_HOOK
    assert infer_sales_step([_msg("in", "Hola")]) == STEP_HOOK

    hotel = [
        _msg("in", "¿Cuánto vale la habitación para el sábado?"),
        _msg("out", "La sencilla queda en $55.000 la noche."),
    ]
    assert infer_sales_step(hotel) == STEP_PRECLOSE

    event = [
        _msg("in", "Busco animación para un cumpleaños"),
        _msg("out", "¿Para cuántos niños y qué fecha?"),
    ]
    assert infer_sales_step(event) == STEP_OFFER

    shoes = hotel + [_msg("in", "Los quiero, ¿cómo pago?")]
    assert infer_sales_step(shoes) == STEP_DATA

    paid = shoes + [_msg("in", "Ya pagué, te mando el comprobante")]
    assert infer_sales_step(paid) == STEP_CONFIRM


def test_the_close_does_not_pressure_or_charge_too_early():
    assert "presiona" in sales_reply_problem("Última oportunidad, solo por hoy.", "¿Cuánto vale?", STEP_OFFER)
    assert "pago" in sales_reply_problem("Paga por Nequi y te lo aparto.", "Hola, ¿qué tienen?", STEP_HOOK)
    assert sales_reply_problem("La sencilla queda en $55.000. ¿Para qué fecha sería?", "¿Cuánto vale?", STEP_OFFER) == ""
    assert "dijo que no" in sales_reply_problem("¿Te lo aparto y pagas por Nequi?", "No gracias", STEP_PRECLOSE)
    assert "pregunta" in sales_reply_problem("¿Fecha? ¿Cuántos?", "Hola", STEP_HOOK)
    assert "ayudar" in sales_reply_problem("Hola, ¿en qué te puedo ayudar?", "Hola", STEP_HOOK)
    assert "todavía no aceptó" in sales_reply_problem(
        "Mientras revisas te dejo la talla 38 separada. ¿Te la aparto?",
        "Ok voy a revisar",
        STEP_PRECLOSE,
    )
    assert "todavía no aceptó" in sales_reply_problem(
        "Te dejo apartada la doble para el sábado. ¿Te la separo?",
        "Ok voy a revisar",
        STEP_PRECLOSE,
    )
    assert "No confirmes" in sales_reply_problem(
        "Listo, tu reserva confirmada.",
        "Ya pagué",
        STEP_CONFIRM,
    )
    assert sales_reply_problem(
        "Queda la doble el sábado en $90.000. Para pagar, Nequi. El equipo revisa el comprobante.",
        "Listo, la quiero. ¿Cómo pago?",
        STEP_DATA,
    ) == ""
    assert "todavía no aceptó" in sales_reply_problem(
        "Si quieres, te los dejo separados mientras lo hablas.",
        "Lo consulto con mi esposa",
        STEP_PRECLOSE,
    )
    assert "no está" in sales_reply_problem(
        "Son tenis de buena calidad. ¿Te los aparto?",
        "Está caro",
        STEP_PRECLOSE,
    )


def test_the_close_uses_each_business_own_advantage():
    hotel = SimpleNamespace(
        ai_system_prompt="Hotel. Cierra pidiendo abono del 50%.",
        promotions="Si reservan 2 noches, 10% en la segunda.",
        restrictions="No bajar el precio de la noche.",
        products_services="Doble con desayuno.",
        payment_methods="",
        delivery_info="",
        location_hours="",
        price_range="",
        seasonal_rules="",
        onboarding_answers={},
    )
    brief = business_close_brief(hotel)
    assert "10% en la segunda" in brief
    assert "No bajar el precio" in brief
    assert "Sus reglas mandan" in brief

    advantages = business_close_advantages(hotel)
    assert "promoción" in sales_reply_problem(
        "La doble queda en $90.000. ¿Te dejo el abono?",
        "Está caro",
        STEP_PRECLOSE,
        advantages=advantages,
        business_rules=business_close_rules(hotel),
        promo=hotel.promotions,
    )
    assert sales_reply_problem(
        "Si se quedan 2 noches, la segunda tiene 10%. ¿Te dejo el abono?",
        "Está caro",
        STEP_PRECLOSE,
        advantages=advantages,
        business_rules=business_close_rules(hotel),
        promo=hotel.promotions,
    ) == ""
    assert "cuando quiera" in sales_reply_problem(
        "Cuando quieras te paso los datos para el abono.",
        "Ok voy a revisar",
        STEP_PRECLOSE,
        business_rules=business_close_rules(hotel),
    )
    assert "forma concreta" in sales_reply_problem(
        "La doble incluye desayuno. ¿Te confirmo la disponibilidad?",
        "Ok voy a revisar",
        STEP_PRECLOSE,
        advantages=advantages,
        business_rules=business_close_rules(hotel),
        promo=hotel.promotions,
    )

    store = SimpleNamespace(
        ai_system_prompt="No apartamos. El cierre es invitar a pasar al local en Laureles.",
        restrictions="No apartamos pedidos.",
        promotions="",
        products_services="Tenis blancos.",
        delivery_info="Solo se recoge en el local de Laureles.",
        payment_methods="",
        location_hours="Laureles, de 10 a 7.",
        price_range="",
        seasonal_rules="",
        onboarding_answers={},
    )
    assert "no aparta" in sales_reply_problem(
        "¿Te los aparto mientras lo revisas?",
        "Ok voy a revisar",
        STEP_PRECLOSE,
        advantages=business_close_advantages(store),
        business_rules=business_close_rules(store),
    )
    assert sales_reply_problem(
        "Puedes pasar al local en Laureles y te los pruebas. ¿Te queda bien mañana?",
        "Ok voy a revisar",
        STEP_PRECLOSE,
        advantages=business_close_advantages(store),
        business_rules=business_close_rules(store),
    ) == ""


@patch("app.application.ai.ai_conversation_service.chat_completion_tools")
def test_the_current_step_reaches_the_model(mock_chat):
    mock_chat.return_value = json.dumps({"message": "¿Para qué fecha sería?", "stage": "conversando"})
    tenant = SimpleNamespace(business_name="Hotel Cannes")
    profile = SimpleNamespace(
        ai_system_prompt="Eres de Hotel Cannes. Cierra pidiendo abono del 50%.",
        payment_methods="Nequi 300 123 4567",
        promotions="Si reservan 2 noches, 10% en la segunda.",
        restrictions="No bajar el precio.",
        onboarding_answers={},
    )
    history = [
        _msg("in", "¿Cuánto vale la sencilla?"),
        _msg("out", "La sencilla queda en $55.000."),
        _msg("in", "Ok voy a revisar"),
    ]
    generate_qualify_reply(tenant=tenant, profile=profile, contact_name="Laura", history=history)
    system = mock_chat.call_args.args[0][0]["content"]
    assert "Paso actual: pre-cierre" in system
    assert "Captura de datos" in system
    assert "10% en la segunda" in system
    assert "Sus reglas mandan" in system
