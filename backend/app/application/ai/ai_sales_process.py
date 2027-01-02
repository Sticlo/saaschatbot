"""Cierre de venta: la IA usa lo que ya tiene a favor cada negocio, sin cambiarle sus reglas."""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

STEP_HOOK = "gancho"
STEP_OFFER = "oferta"
STEP_PRECLOSE = "precierre"
STEP_DATA = "datos"
STEP_CONFIRM = "confirmacion"

SALES_STEPS = """

Las etapas orientan el cierre. La forma de cerrar, lo que ofrece y lo que no promete las pone cada negocio: sus reglas mandan sobre cualquier ejemplo.
1. Gancho y calificación: si solo saludó, una pregunta corta de qué necesita. Responde lo que preguntó y, si falta, UNA pregunta para saber qué necesita, para cuándo y para cuántos.
2. Oferta y prueba social: recomienda UNA opción de ESTE negocio, con su precio si está escrito, y una prueba real solo si también está escrita (qué incluye, calificación, reseñas). No inventes clientes, testimonios, materiales, beneficios ni cupos.
3. Pre-cierre: si duda, está caro o lo va a pensar, valida en pocas palabras y usa UNA ventaja que este negocio ya tenga: qué incluye, una promoción vigente, la opción más económica, un abono o unas cuotas. Después pide el siguiente paso que ESE negocio use: abono, cita, pedido, visita al local, seña o pago. No uses «apartar» si este negocio no aparta. Una sola vez. Sin ruegos ni urgencia falsa.
4. Captura de datos: cuando ya eligió, pide lo que falte para dejarlo listo según este negocio.
5. Confirmación: resume qué quedó, el total si lo tienes, y el siguiente paso. No digas que el pago o la reserva ya quedaron confirmados: eso lo verifica el equipo.
No digas que ya quedó apartado, reservado o separado si el cliente todavía no lo aceptó.
Si dice que no, agradécele y para. Una pregunta por mensaje. No mandes el mismo cierre dos veces seguidas."""

_STEP_NOW = {
    STEP_HOOK: "Paso actual: gancho y calificación. Responde y pregunta solo lo que falte para entender qué necesita.",
    STEP_OFFER: "Paso actual: oferta y prueba social. Recomienda una opción de este negocio, con su precio si lo tienes, y una prueba real solo si está escrita.",
    STEP_PRECLOSE: "Paso actual: pre-cierre. El cliente ya vio la oferta y no ha cerrado. Usa una ventaja que este negocio ya tenga y pide su siguiente paso. Sin presionar.",
    STEP_DATA: "Paso actual: captura de datos. Ya eligió. Pide solo lo que falte para dejarlo listo, como cierre este negocio.",
    STEP_CONFIRM: "Paso actual: confirmación. Resume qué quedó y qué sigue. No confirmes tú el pago ni la reserva.",
}

_NO_RE = re.compile(r"\b(?:no gracias|no me interesa|no quiero|ya no|no necesito)\b")
_CONFIRM_RE = re.compile(r"\b(?:ya pague|ya consigne|comprobante|ya transferi|ya reserve)\b")
_CHOSE_RE = re.compile(
    r"\b(?:lo quiero|la quiero|me lo llevo|quiero reserv|quiero comprar|quiero apart|"
    r"como pago|donde pago|separar|hagamoslo|de una|la opcion|esa misma)\b"
)
_NEED_RE = re.compile(
    r"\b(?:precio|cuanto|cuesta|vale|fecha|personas|noche|habitacion|glamping|"
    r"cumple|evento|talla|para el|quiero|busco|tienen)\b"
)
_STALL_OR_PRICE_RE = re.compile(
    r"\b(?:caro|barato|pensarlo|lo pienso|voy a revisar|lo reviso|lo consulto|"
    r"te aviso|lo miro|despues te aviso)\b"
)
_PRESSURE_RE = re.compile(
    r"\b(?:ultima oportunidad|solo por hoy|se va a acabar|no te lo pierdas|"
    r"tienes que decidir|ahora o nunca|te lo ruego|por favor compra)\b"
)
_PAY_RE = re.compile(r"\b(?:nequi|daviplata|transfer|consigna|abono|como pagar|cuenta de ahorros)\b")
_HELD_RE = re.compile(
    r"\b(?:te (?:los |las |lo |la )?dejo (?:\w+ ){0,6}(?:apartad|separad)|te dejo apartad|te dejo separad|"
    r"ya te (?:la |lo |los |las )?apart|"
    r"quedo apartad|quedo separad|quedo reservad|ya quedo reservad|reserva confirmada)\w*"
)
_HELP_RE = re.compile(r"\ben que te (?:puedo )?ayud")
_WAIT_RE = re.compile(r"\b(?:cuando quieras|cuando quiera|aqui te esperamos|que tengas)\b")
_CONFIRMED_RE = re.compile(
    r"\b(?:reserva confirmada|pago confirmado|ya recibi(?:mos)? el pago|ya quedo confirmad)\w*"
)
_INVENTED_RE = re.compile(r"\b(?:buena calidad|alta calidad|uso diario|de cuero|en cuero)\b")
_HOLD_RE = re.compile(r"\b(?:apart|separ)\w*")
_NO_HOLD_RE = re.compile(r"\bno apart")
_CLOSE_MOVES = (
    (re.compile(r"\babono"), re.compile(r"\babono|\b50%|\b50 %")),
    (re.compile(r"\bsena"), re.compile(r"\bsena|\b30")),
    (re.compile(r"\blocal"), re.compile(r"\blocal|\bpasar|\bprobar|\bvisita")),
)
_STOP = frozenset(
    "para este esta estos estas como cuando donde desde hasta porque sobre entre tiene tienen "
    "noche noches persona personas precio precios incluye incluido".split()
)


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return " ".join("".join(c for c in decomposed if not unicodedata.combining(c)).lower().split())


def _body(message: object) -> str:
    from app.application.ai.prompt_guard import visible_text

    return visible_text(getattr(message, "transcript", None) or getattr(message, "body", None) or "")


def _field(profile: object, key: str) -> str:
    if profile is None:
        return ""
    value = getattr(profile, key, None)
    if value is not None and str(value).strip():
        return str(value).strip()
    raw = getattr(profile, "onboarding_answers", None)
    if isinstance(raw, dict) and raw.get(key):
        return str(raw.get(key)).strip()
    return ""


def _split(history: Iterable[object]) -> tuple[list[str], list[str]]:
    inbound: list[str] = []
    outbound: list[str] = []
    for message in history:
        text = _body(message).strip()
        if not text:
            continue
        if getattr(message, "direction", "") == "in":
            inbound.append(text)
        else:
            outbound.append(text)
    return inbound, outbound


def infer_sales_step(history: Iterable[object]) -> str:
    inbound, outbound = _split(history)
    client = _plain(" ".join(inbound))
    bot = _plain(" ".join(outbound))
    last = _plain(inbound[-1] if inbound else "")
    if not client or _NO_RE.search(last):
        return STEP_HOOK
    if _CONFIRM_RE.search(client):
        return STEP_CONFIRM
    if _CHOSE_RE.search(client):
        return STEP_DATA
    quoted = "$" in " ".join(outbound) or "vale" in bot or "queda en" in bot
    if quoted:
        return STEP_PRECLOSE
    if _NEED_RE.search(client):
        return STEP_OFFER
    return STEP_HOOK


def business_close_advantages(profile: object, products: Optional[list] = None) -> str:
    """Lo que este negocio ya tiene escrito y sirve para cerrar."""
    parts = [
        _field(profile, "promotions"),
        _field(profile, "products_services"),
        _field(profile, "price_range"),
        _field(profile, "delivery_info"),
        _field(profile, "location_hours"),
    ]
    for product in products or []:
        name = str(getattr(product, "name", "") or "").strip()
        price = getattr(product, "price_cop", None)
        if name:
            parts.append(f"{name} {price or ''}".strip())
    return "\n".join(part for part in parts if part)


def business_close_rules(profile: object) -> str:
    return "\n".join(
        part
        for part in (
            _field(profile, "ai_system_prompt"),
            _field(profile, "restrictions"),
            _field(profile, "delivery_info"),
            _field(profile, "payment_methods"),
        )
        if part
    )


def business_close_brief(profile: object, products: Optional[list] = None) -> str:
    """Resume, para el cierre, las reglas y ventajas que ya tiene este negocio."""
    rows = (
        ("Qué ofrece", "products_services"),
        ("Precios", "price_range"),
        ("Promociones vigentes", "promotions"),
        ("Cómo se paga o se abona", "payment_methods"),
        ("Entrega o cómo se atiende", "delivery_info"),
        ("Dónde y cuándo", "location_hours"),
        ("No debe prometer", "restrictions"),
        ("Temporada", "seasonal_rules"),
    )
    lines = []
    for label, key in rows:
        value = _field(profile, key)
        if value:
            lines.append(f"- {label}: {value}")
    for product in products or []:
        name = str(getattr(product, "name", "") or "").strip()
        price = getattr(product, "price_cop", None)
        if name and price:
            lines.append(f"- Opción: {name}, ${int(price):,}".replace(",", "."))
    stored = _field(profile, "ai_system_prompt")
    if stored and not lines:
        lines.append("- Usa la información y las reglas que ya tiene este negocio en sus instrucciones.")
    if not lines:
        return (
            "\n\nCierre de este negocio: usa solo lo que ya está en su información. "
            "No cambies sus reglas ni inventes una forma de cerrar."
        )
    return (
        "\n\nCierre de este negocio. Sus reglas mandan sobre cualquier ejemplo genérico.\n"
        "Para cerrar, usa solo lo que este negocio ya tiene a favor:\n"
        + "\n".join(lines)
        + "\nEl siguiente paso es el de este negocio. Si sus reglas dicen abono, cita, seña, "
        "visita al local o pago, cierra así. No ofrezcas apartar si este negocio no aparta. "
        "No inventes descuentos ni cambies lo que no debe prometer."
    )


def sales_step_block(step: str) -> str:
    now = _STEP_NOW.get(step, _STEP_NOW[STEP_HOOK])
    return SALES_STEPS + "\n" + now


def _advantage_tokens(advantages: str) -> set[str]:
    plain = _plain(advantages)
    words = {w for w in re.findall(r"[a-z0-9%]{4,}", plain) if w not in _STOP}
    words.update(re.findall(r"\d+%", plain))
    return words


def _uses_advantage(reply: str, advantages: str) -> bool:
    tokens = _advantage_tokens(advantages)
    if not tokens:
        return True
    text = _plain(reply)
    return any(token in text for token in tokens)


def sales_reply_problem(
    reply: str,
    client_text: str,
    step: str,
    advantages: str = "",
    business_rules: str = "",
    promo: str = "",
) -> str:
    """Nota para reescribir un cierre que presiona, ignora al negocio o suelta la venta."""
    text = _plain(reply)
    client = _plain(client_text)
    rules = _plain(business_rules)
    if not text:
        return ""
    if _NO_RE.search(client) and (_PAY_RE.search(text) or re.search(r"\bapart", text)):
        return (
            "El cliente dijo que no. No le ofrezcas pagar ni apartar. Agradécele en una frase y deja la puerta abierta. "
            "Escríbela otra vez en el mismo formato JSON."
        )
    if _PRESSURE_RE.search(text):
        return (
            "Esa respuesta presiona. Quítala la urgencia y el ruego. Deja la opción concreta y una sola pregunta suave. "
            "Escríbela otra vez en el mismo formato JSON."
        )
    if step in {STEP_HOOK, STEP_OFFER} and _PAY_RE.search(text) and not _CHOSE_RE.search(client):
        return (
            "Todavía no eligió. No pidas el pago aún. Recomienda la opción, da el precio si lo tienes y pregunta el siguiente dato. "
            "Escríbela otra vez en el mismo formato JSON."
        )
    if _HELP_RE.search(text):
        return (
            "No preguntes «¿en qué te puedo ayudar?». Saluda corto y haz una sola pregunta de qué necesita. "
            "Escríbela otra vez en el mismo formato JSON."
        )
    if (reply or "").count("?") > 1:
        return (
            "Hiciste más de una pregunta. Deja una sola, la que acerque al siguiente paso. "
            "Escríbela otra vez en el mismo formato JSON."
        )
    accepted = bool(_CHOSE_RE.search(client) or _CONFIRM_RE.search(client))
    if _HELD_RE.search(text) and not accepted:
        return (
            "El cliente todavía no aceptó. No digas que ya quedó apartado o reservado. "
            "Deja la opción concreta y pide el siguiente paso de este negocio. "
            "Escríbela otra vez en el mismo formato JSON."
        )
    if _NO_HOLD_RE.search(rules) and _HOLD_RE.search(text):
        return (
            "Este negocio no aparta. No ofrezcas apartar ni separar. Cierra con el siguiente paso que sí usa este negocio. "
            "Escríbela otra vez en el mismo formato JSON."
        )
    if _STALL_OR_PRICE_RE.search(client) and _WAIT_RE.search(text):
        return (
            "El cliente no cerró. No lo dejes para cuando quiera. Pide ahora el siguiente paso de este negocio, "
            "con una sola pregunta. Escríbela otra vez en el mismo formato JSON."
        )
    if (
        step == STEP_PRECLOSE
        and not accepted
        and re.search(r"\b(?:nequi|daviplata|cuenta de ahorros)\b", text)
    ):
        return (
            "Todavía no aceptó. Puedes mencionar el abono o la seña, pero no pases aún los datos de pago. "
            "Pregunta si quiere seguir. Escríbela otra vez en el mismo formato JSON."
        )
    if step == STEP_PRECLOSE and _STALL_OR_PRICE_RE.search(client):
        for needed, present in _CLOSE_MOVES:
            if needed.search(rules) and not present.search(text):
                return (
                    "Este negocio cierra de una forma concreta y la respuesta no la pidió. "
                    "Usa esa forma de cerrar, sin inventar otra. Escríbela otra vez en el mismo formato JSON."
                )
    caro = bool(re.search(r"\b(?:caro|barato)\b", client))
    if step == STEP_PRECLOSE and caro and promo and not _uses_advantage(reply, promo):
        return (
            "El cliente dijo que está caro. Usa la promoción que este negocio ya tiene vigente, sin inventar otra. "
            "Después pide el siguiente paso de este negocio. Escríbela otra vez en el mismo formato JSON."
        )
    if (
        step == STEP_PRECLOSE
        and _STALL_OR_PRICE_RE.search(client)
        and advantages
        and not _uses_advantage(reply, advantages)
    ):
        return (
            "El cliente no cerró. Usa una ventaja que este negocio ya tiene escrita, como lo que incluye, "
            "una promoción, la opción más económica, un abono o unas cuotas. No inventes. "
            "Después pide el siguiente paso de este negocio. Escríbela otra vez en el mismo formato JSON."
        )
    if _CONFIRMED_RE.search(text):
        return (
            "No confirmes tú el pago ni la reserva. Resume lo acordado y di que el equipo lo revisa. "
            "Escríbela otra vez en el mismo formato JSON."
        )
    if _INVENTED_RE.search(text):
        return (
            "Afirmaste algo que no está en la información del negocio. Quítalo y usa solo lo que sí está escrito. "
            "Escríbela otra vez en el mismo formato JSON."
        )
    return ""
