from __future__ import annotations

from app.application.ai.ai_auto_enable_service import is_whatsapp_business_greeting
from app.application.ai.ai_service import _strip_duplicate_welcome


def test_detects_hotel_cannes_whatsapp_business_greeting():
    canned = (
        "¡Hola! 👋 Bienvenido(a) a Hotel Cannes Medellín 🏨\n\n"
        "¡Claro que sí! Con gusto te ayudamos con tu reserva 😊\n\n"
        "Para confirmar disponibilidad, cuéntanos: 📅 ¿Qué fecha de ingreso y salida necesitas?"
    )
    assert is_whatsapp_business_greeting(canned) is True
    assert is_whatsapp_business_greeting("La sencilla queda en $55.000 la noche") is False


def test_strips_duplicate_welcome_paragraph():
    reply = (
        "¡Hola! 👋 Bienvenido a Hotel CANNES Medellín 🏨\n\n"
        "¡Claro que sí! Con gusto te ayudamos con tu reserva 😊\n\n"
        "¿Para qué fecha de ingreso y salida sería?"
    )
    cleaned = _strip_duplicate_welcome(reply)
    assert "Bienvenido" not in cleaned
    assert "fecha" in cleaned.lower()
