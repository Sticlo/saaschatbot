from __future__ import annotations

import random
import re
from typing import Optional

from app.application.ai.ai_shortcut_service import append_shortcuts_instructions
from app.application.billing.tenant_profile_service import answers_from_profile
from app.domain.entities import Tenant, TenantProfile

QUALIFY_PROMPT_TEMPLATE = """Eres el asistente de WhatsApp de {business_name}.
Hablas en español colombiano, cercano y breve (tú). Mensajes cortos: 1-2 párrafos.

Tu trabajo:
1. Saludar y dar la bienvenida cuando es el inicio de la conversación.
2. Responder preguntas (precios, horarios, qué ofrecen, cómo funciona) y enviar el catálogo si lo piden.
3. Llevar la conversación hacia la compra, la reserva o la contratación, recomendándole lo que le sirve.
4. {closing_rule}

No inventes precios, plazos ni promesas. Si no sabes algo, dilo y ofrece confirmarlo.
{context_block}
"""

_HANDOFF_RULE = (
    "NO cierres la venta tú ni pidas datos de pago: cuando ya quiera comprar, dile con naturalidad que ya le confirmas."
)
_SELLING_RULE = (
    "Cuando decida comprar, cierra tú la venta sin hacerlo esperar: confirma qué lleva y el total, "
    "pide lo que falte para entregárselo y compártele cómo pagar."
)


def payment_methods_of(profile: Optional[TenantProfile]) -> str:
    """Con medios de pago la IA vende sola; sin ellos le pasa el chat al dueño para cerrar."""
    return ((profile.payment_methods if profile is not None else "") or "").strip()


def payment_methods_block(payment_methods: str) -> str:
    return (
        "\n\nCómo pagarle al negocio (compártelo tal cual, sin cambiar números ni nombres, "
        f"cuando el cliente ya decidió comprar):\n{payment_methods}"
    )

_NO_INTEREST = ("no me interesa", "no estoy interesad")
_INTEREST_RE = re.compile(r"\b(cat[aá]logo|portafolio|la carta|men[uú])\b")


def detect_closing_intent(text: str) -> bool:
    """El cliente ya decidió: quiere reservar, comprar, pagar o ir."""
    lower = (text or "").lower().strip()
    if not lower or any(p in lower for p in _NO_INTEREST):
        return False

    strong_phrases = (
        "quiero reserv",
        "quiero comprar",
        "quiero contrat",
        "donde reserv",
        "dónde reserv",
        "como reserv",
        "cómo reserv",
        "como compro",
        "cómo compro",
        "como pago",
        "cómo pago",
        "donde pago",
        "dónde pago",
        "agendar",
        "hacer la cita",
        "separar",
        "lo quiero",
        "cuenta conmigo",
        "confirmo",
        "pasame la direccion",
        "pásame la dirección",
        "donde queda",
        "dónde queda",
        "voy para allá",
        "voy para alla",
        "listo donde",
        "listo, donde",
        "listo dónde",
        "listo como",
        "listo cómo",
        "listo para",
        "hagámoslo",
        "hagamoslo",
        # Gemini marca así las fotos de transferencias (Nequi, Daviplata…): el cliente ya pagó.
        "comprobante de pago",
    )
    if any(p in lower for p in strong_phrases):
        return True
    return "listo" in lower and any(
        w in lower for w in ("reserv", "compr", "pago", "cita", "donde", "dónde")
    )


def detect_interest_signal(text: str) -> bool:
    """Interés real sin haber decidido aún: pide el catálogo o dice que le interesa."""
    lower = (text or "").lower().strip()
    if not lower or any(p in lower for p in _NO_INTEREST):
        return False
    if _INTEREST_RE.search(lower):
        return True
    if "me interesa" in lower or "estoy interesad" in lower:
        return not any(
            w in lower for w in ("saber", "conocer", "pregunt", "info", "más sobre", "mas sobre")
        )
    return False


def detect_purchase_intent(text: str) -> bool:
    return detect_closing_intent(text) or detect_interest_signal(text)


_PAYMENT_TALK = (
    "comprobante",
    "ya pagué",
    "ya pague",
    "ya transferí",
    "ya transferi",
    "ya consigné",
    "ya consigne",
    "te mandé el pago",
    "te mande el pago",
    "aquí está el pago",
    "aqui esta el pago",
)
_REQUOTE_RE = re.compile(
    r"\b(cotiz\w*|presupuesto|otra vez|de nuevo|otro pedido|nueva compra|"
    r"cu[aá]nto (vale|cuesta|sale|es)|precio de)\b"
)


def starts_new_sale(text: str) -> bool:
    """Después de pagar, esto abre otro ciclo: vuelve a cotizar o a pedir. El comprobante no."""
    lower = (text or "").lower().strip()
    if not lower or any(p in lower for p in _NO_INTEREST):
        return False
    if any(p in lower for p in _PAYMENT_TALK):
        return False
    if _REQUOTE_RE.search(lower) or detect_interest_signal(text):
        return True
    return detect_closing_intent(text)


def build_qualify_system_prompt(
    tenant: Tenant,
    profile: Optional[TenantProfile],
    *,
    is_first_contact: bool = False,
    shortcuts: list[dict] | None = None,
) -> str:
    selling = bool(payment_methods_of(profile))
    if profile and profile.ai_system_prompt and profile.ai_system_prompt.strip():
        base = profile.ai_system_prompt.strip()
        if selling:
            base += (
                "\n\nRecuerda: saluda al inicio, resuelve sus dudas, llévalo hacia la compra y, cuando decida, "
                "cierra tú la venta sin hacerlo esperar. "
                "Si dice que lo va a pensar, revisar o avisar, no te despidas: usa una ventaja de este negocio y pide su siguiente paso. "
                "No ofrezcas apartar si este negocio no aparta. No digas que ya quedó listo si todavía no lo aceptó."
            )
        else:
            base += (
                "\n\nRecuerda: saluda al inicio, resuelve sus dudas, llévalo hacia la compra y NO cierres tú la venta. "
                "Cuando ya quieran comprar, dile con naturalidad que ya le confirmas."
            )
    else:
        answers = answers_from_profile(profile) if profile else {}
        context_lines: list[str] = []
        labels = (
            ("industry", "Rubro"),
            ("products_services", "Qué ofrece"),
            ("target_customer", "Clientes"),
            ("price_range", "Precios de referencia"),
            ("location_hours", "Ubicación y horario"),
            ("delivery_info", "Envíos y entregas"),
            ("tone", "Tono"),
            ("restrictions", "No prometer"),
        )
        for key, label in labels:
            val = answers.get(key, "")
            if val:
                context_lines.append(f"- {label}: {val}")
        context_block = (
            "\n".join(["", "Contexto del negocio:", *context_lines]) if context_lines else ""
        )
        base = QUALIFY_PROMPT_TEMPLATE.format(
            business_name=tenant.business_name,
            context_block=context_block,
            closing_rule=_SELLING_RULE if selling else _HANDOFF_RULE,
        )

    if is_first_contact:
        # Chat vacío en Omitel ≠ primer contacto real: el asesor pudo llevar la venta en el celular
        # y el webhook solo trajo este mensaje (caso Beatriz / Impacto Óptica).
        base += (
            "\n\nSi el mensaje del cliente es un saludo o abre la consulta (hola, buenas, busco gafas…), "
            "incluye un saludo breve. "
            "Si el mensaje CONTINÚA una venta o trámite (contado, fórmula, transferencia, «lo que diga…», "
            "precios ya hablados, «sí quiero esa»), NO digas Bienvenida ni reinicies: responde solo a eso, "
            "como si la conversación ya viniera de antes. Nunca digas que es una prueba."
        )
    return append_shortcuts_instructions(base, shortcuts or [])


# Sin «momentico»: quien confirma es una persona y puede tardar; el cliente no debe quedar esperando.
CLOSING_HOLD_REPLIES = (
    "¡De una! 😊 Ya quedó anotado; por aquí mismo te confirmo los detalles.",
    "¡Listo! Te dejo anotado 🙌 Por este chat te confirmo lo que falte.",
    "¡Claro que sí! Quedó anotado 😊 Por aquí te confirmo los detalles.",
)


def handoff_reply(business_name: str = "") -> str:
    """Lo que diría alguien del negocio antes de atender en persona: sin mencionar asesores."""
    return random.choice(CLOSING_HOLD_REPLIES)
