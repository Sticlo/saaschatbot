from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy.orm import Session

from app.application.ai.ai_knowledge_service import clean_topic
from app.application.ai.ai_memory_service import NOTES_RULE, parse_notes
from app.application.outbound.quick_shortcut_service import find_shortcut
from app.application.products.product_service import find_by_ref, list_products, photo_caption, product_ref
from app.application.whatsapp.whatsapp_service import (
    mark_customer_messages_read,
    send_document_message,
    send_image_message,
    send_text_message,
)
from app.domain.entities import Conversation, Message, Tenant, WhatsAppSession
from app.infrastructure.cache.redis_client import get_redis

if TYPE_CHECKING:
    from app.application.ai.ai_appointment_service import BookSlotRequest

log = logging.getLogger(__name__)

_SHORTCUT_PREVIEW_LEN = 120

_CATALOG_KNOWLEDGE_CHARS = 6000
SHORTCUT_SENT_TTL_SECONDS = 7 * 24 * 3600
SHORTCUT_RESEND_GUARD_SECONDS = 30 * 60
ATTACHMENT_TYPES = ("image", "document")
# Lo máximo que WhatsApp muestra como texto de una foto o un archivo.
CAPTION_MAX_CHARS = 1024

_JSON_REPLY_INSTRUCTION = """
Atajos rápidos que puedes enviar al cliente (botones con contenido listo):
{shortcut_lines}
{catalog_block}
Cuando el cliente pida menú, carta, fotos, precios, catálogo o algo que coincida con un atajo,
responde con un mensaje breve y envía ese atajo (shortcut_id).
Si un atajo tiene "enviarlo cuando", el dueño te dijo cuándo usarlo: si el cliente pregunta o habla de
eso (aunque lo diga con otras palabras), envía ese atajo en esa respuesta.
Si un atajo dice "ya enviado en este chat", NO lo vuelvas a enviar: responde con la
información que conoces o recuérdale que se lo compartiste arriba. Solo reenvíalo si el
cliente lo pide otra vez de forma explícita (por ejemplo "mándamelo de nuevo").
- Si pregunta por abono, anticipo, cómo separar/reservar, formulario, contrato o datos de pago:
  responde SOLO en texto (shortcut_id null). PROHIBIDO reenviar el PDF/portafolio/catálogo del
  servicio en esa respuesta. El PDF solo si pide explícitamente catálogo, portafolio, PDF u opciones.
- Si en message dices que envías, compartes o pasas algo ("te lo envío", "aquí tienes el menú"),
  pon su shortcut_id en esa misma respuesta. Nunca prometas un envío sin shortcut_id.
- El PDF se adjunta con shortcut_id. No escribas el nombre del archivo ni el signo 📄 en message:
  eso no manda el documento, solo un texto que el cliente no puede abrir.
- Usa solo shortcut_id de la lista de arriba. No inventes ids.
- No repitas en message el contenido completo del atajo; el atajo se envía aparte.
- Si ningún atajo aplica, shortcut_id debe ser null.
"""

STAGE_CHATTING = "conversando"
STAGE_INTERESTED = "interesado"
STAGE_CLOSING = "cierre"
STAGE_RANK = {STAGE_CHATTING: 0, STAGE_INTERESTED: 1, STAGE_CLOSING: 2}

_REPLY_FORMAT = """

Responde SOLO con JSON válido (sin markdown), exactamente con estas claves:
{{"message":"tu respuesta al cliente","shortcut_id":null,{photo_key}"book_slot":null,"move_slot":null,"cancel_slot":false,"stage":"conversando","missing":"","chosen":"","notes":null{order_key}}}
{key_rules}missing = si el cliente preguntó algo que NO está en la información del negocio y por eso no pudiste
responderlo, escribe en pocas palabras qué dato te faltó (ej. "costo del envío a Cali", "si hay talla 42").
Si pudiste responder todo, "". No lo uses para cosas que el cliente debe decirte (su dirección, su talla).

chosen = si en este mensaje el cliente elige un producto, paquete o servicio concreto (por ejemplo manda
un pantallazo o foto del catálogo y dice «me gustó este», «quiero este»), su nombre tal como aparece en
«Productos del negocio» (o en la imagen, si no está en la lista); si no eligió nada, "".
Cuando elige así: confírmale cuál es y su precio, solo si está en la información del negocio, y pídele el
siguiente dato para dejarlo listo (ej. fecha y ciudad del evento, talla, cantidad). Si en la imagen se ven
varios y no está claro cuál le gustó, chosen = "" y pregúntale cuál fue, nombrando las opciones que se ven.
{notes_rule}
stage = en qué punto está el cliente, mirando toda la conversación:
- "conversando": saluda, charla o pregunta en general; aún no muestra intención de compra.
- "interesado": muestra interés real: pide el catálogo, la carta o fotos; pregunta precio, talla,
  color o disponibilidad de algo concreto; pregunta por envíos o domicilios.
- "cierre": ya decidió: quiere pedir, pagar, apartar o reservar, pide datos para pagar o la
  dirección para ir, o confirma que lo lleva.
{closing_rules}"""

_HANDOFF_CLOSING = """Si el stage es "cierre": responde cálido y natural, como alguien del negocio. Si aún falta un dato
para dejar el pedido listo (qué, cuándo, talla, dirección), pídelo. Cuando lo tengas, resume en una
frase lo que quedó acordado para que sienta que quedó anotado, y dile que por este chat le
confirmas lo que falte (ej. «¡Listo, Juan! Te dejo anotado el post para Facebook el lunes 12 ✅
Por aquí mismo te confirmo el precio y los detalles»). Nunca digas «dame un momentico», «ya te
confirmo» ni nada que lo haga esperar una respuesta en minutos: la confirmación la da una
persona del negocio y puede tardar. No digas que lo pasas con un asesor u otra persona ni que
eres un bot. No pidas datos de pago."""

_SELLING_CLOSING = """Si el stage es "cierre": cierra tú la venta, cálido y natural, como alguien del negocio:
1. Confirma qué lleva (producto o servicio, variante o talla, cantidad) y el total, solo con precios
   que estén en la información del negocio.
2. Si hay que entregárselo, pide en un solo mensaje lo que falte: nombre, dirección, barrio y ciudad
   (o si prefiere recoger, cuando el negocio tenga local).
3. Compártele cómo pagar, tal cual está en «Cómo pagarle al negocio». Nunca inventes números de
   cuenta, links ni medios de pago que no estén ahí.
4. Cuando mande el comprobante, agradécele y dile que su pedido quedó registrado y qué sigue.
Si algo no está en la información del negocio (un precio, si hay existencias, el costo del envío),
no lo inventes ni lo adivines: dile «te confirmo por aquí apenas lo revise», ponlo en missing y sigue
con lo demás.
No digas que lo pasas con un asesor u otra persona ni que eres un bot.

order = null mientras el cliente no haya confirmado qué lleva. Cuando lo confirme y tengas cómo
entregárselo, llénalo (y repítelo igual en las respuestas siguientes, actualizando lo que cambie):
{"items":"2 camisetas negras talla M","total":"$120.000","customer":"Laura Gómez","delivery":"Cra 45 #10-20, Laureles, Medellín","payment":"Nequi","paid":false,"invoice_requested":false,"invoice_id_type":"","invoice_number":"","invoice_name":"","invoice_email":""}
- total: solo si sale de los precios del negocio; si no lo sabes, "".
- delivery: dirección completa, o "recoge en el local".
- payment: el medio que eligió; "" si aún no lo dice.
- paid: true solo si ya mandó el comprobante o la foto de la transferencia.
- Si pide factura electrónica, invoice_requested true. Pídele solo nombre o razón social, cédula o NIT, y el correo si quiere recibirla. No pidas dirección, teléfono ni RUT para facturar. invoice_id_type es "13" si es cédula o "31" si es NIT. No digas que ya está emitida: el equipo la revisa y la emite.
Para citas y reservas no uses order."""


def reply_format_instruction(
    *, has_shortcuts: bool, booking_enabled: bool, selling: bool = False, has_photos: bool = False
) -> str:
    rules = []
    if not has_shortcuts:
        rules.append("- shortcut_id siempre null (no hay atajos).")
    if has_photos:
        rules.append(
            f'- photo_ref = ref de un producto con 📷 cuando el cliente quiere verlo (también si dice '
            f'«mostrar», «cómo es», «ver la habitación» o pide video), "{PHOTOS_ALL}" solo si pide ver '
            "todas/ambas sin nombrar marca. Preferí 1 producto concreto: mandar el catálogo entero en "
            "ráfaga arriesga el número. Si pide catálogo o fotos de una marca (Singer, KANSEW…), "
            "usa refs de ESA marca — nunca \"todas\" del inventario ni otra marca. Si dices «Mira 👇» "
            "o que le pasas fotos, photo_ref OBLIGATORIO: sin eso el cliente no recibe nada. "
            "Si no toca mostrar, null."
        )
    if not booking_enabled:
        rules.append(
            "- book_slot, move_slot y cancel_slot siempre null o false. Si piden una cita o reserva, no la confirmes tú: es stage \"cierre\"."
        )
    key_rules = ("\n".join(rules) + "\n") if rules else ""
    return _REPLY_FORMAT.format(
        key_rules=key_rules,
        photo_key='"photo_ref":null,' if has_photos else "",
        order_key=',"order":null' if selling else "",
        notes_rule=NOTES_RULE,
        closing_rules=_SELLING_CLOSING if selling else _HANDOFF_CLOSING,
    )

_CATALOG_BLOCK = """
Lo que sabes de los productos (sacado del catálogo/carta del negocio):
{catalog_text}

Usa esta información para responder preguntas concretas (precios, tallas, sabores,
disponibilidad). No inventes productos ni precios que no estén aquí. Si un producto también está en
«Productos del negocio», su precio y disponibilidad mandan sobre lo que diga el catálogo.
Si un archivo trae «Reglas de este archivo», cúmplelas siempre: dicen qué incluye cada opción y qué no.
Si el cliente pide algo especial para una opción (un personaje, una temática, un adicional) y ni el
archivo ni sus reglas dicen que ESA opción lo incluye, no le digas que sí ni lo supongas: dile que se lo
confirmas, ponlo en missing y, si las reglas dicen en qué opción sí está, ofrécele esa opción.
Que el archivo diga «temática libre», «a tu gusto» o «personalizable» no quiere decir que cualquier
personaje, figura o decoración especial vaya sin costo extra: si pide uno concreto (ej. safari, un
personaje) o cambiar lo que muestra la imagen, dile que sí se puede revisar y que le confirmas si tiene
costo adicional, y ponlo en missing; salvo que las reglas del archivo ya digan que va incluido.
"""


@dataclass(frozen=True)
class AiGeneratedReply:
    message: str
    shortcut_id: Optional[str] = None
    book_slot: Optional["BookSlotRequest"] = None
    move_slot: Optional["BookSlotRequest"] = None
    cancel_slot: bool = False
    stage: str = STAGE_CHATTING
    order: Optional["OrderSummary"] = None
    # Lo que el cliente preguntó y no está en la información del negocio.
    missing: str = ""
    # Producto (ref) cuyas fotos se envían después del mensaje.
    photo_ref: Optional[str] = None
    # Producto o paquete que el cliente acaba de elegir (ej. «me gustó este» con un pantallazo).
    chosen: str = ""
    # Flujo del negocio que se envía antes del mensaje (ver ai_flow_service).
    flow_id: Optional[str] = None
    # Lista completa de lo que se recuerda del cliente; None = nada nuevo (ver ai_memory_service).
    notes: Optional[tuple[str, ...]] = None


@dataclass(frozen=True)
class OrderSummary:
    items: str
    total: str = ""
    customer: str = ""
    delivery: str = ""
    payment: str = ""
    paid: bool = False
    invoice_requested: bool = False
    invoice_id_type: str = ""
    invoice_number: str = ""
    invoice_name: str = ""
    invoice_email: str = ""
    # (ref del producto, cantidad): con esto se descuenta lo vendido.
    lines: tuple[tuple[str, int], ...] = ()


_ORDER_FIELD_MAX = 300
_REF_RE = re.compile(r"^[0-9a-f]{8}$")


def _order_lines(raw: Any) -> tuple[tuple[str, int], ...]:
    if not isinstance(raw, list):
        return ()
    out: list[tuple[str, int]] = []
    for item in raw[:30]:
        if not isinstance(item, dict):
            continue
        ref = str(item.get("ref") or "").strip().lower()
        try:
            qty = int(item.get("qty", 1))
        except (TypeError, ValueError):
            continue
        if _REF_RE.match(ref) and 0 < qty <= 999:
            out.append((ref, qty))
    return tuple(out)


def parse_order(raw: Any) -> Optional[OrderSummary]:
    if not isinstance(raw, dict):
        return None

    def field(key: str) -> str:
        value = raw.get(key)
        if isinstance(value, list):
            value = ", ".join(str(v) for v in value if v)
        if value is None or isinstance(value, (dict, bool)):
            return ""
        text = " ".join(str(value).split())
        return "" if text.lower() in {"null", "none"} else text[:_ORDER_FIELD_MAX]

    items = field("items")
    if not items:
        return None
    paid = raw.get("paid")
    return OrderSummary(
        items=items,
        total=field("total"),
        customer=field("customer"),
        delivery=field("delivery"),
        payment=field("payment"),
        paid=paid is True or str(paid).strip().lower() == "true",
        invoice_requested=raw.get("invoice_requested") is True
        or str(raw.get("invoice_requested") or "").strip().lower() == "true",
        invoice_id_type=field("invoice_id_type")[:4],
        invoice_number=field("invoice_number")[:32],
        invoice_name=field("invoice_name")[:160],
        invoice_email=field("invoice_email")[:180],
        lines=_order_lines(raw.get("lines")),
    )


def _preview_text(text: str) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= _SHORTCUT_PREVIEW_LEN:
        return cleaned
    return cleaned[: _SHORTCUT_PREVIEW_LEN - 1] + "…"


def format_shortcut_line(shortcut: dict[str, Any]) -> str:
    sid = str(shortcut.get("id") or "")
    label = str(shortcut.get("label") or "").strip()
    kind = str(shortcut.get("type") or "text").lower()
    if kind == "image":
        content = f"imagen ({label})"
    elif kind == "document":
        content = f"archivo PDF ({shortcut.get('file_name') or label})"
    else:
        content = _preview_text(str(shortcut.get("text") or ""))
    line = f'- id="{sid}" | botón="{label}" | tipo={kind} | contenido: {content}'
    send_when = " ".join(str(shortcut.get("send_when") or "").split())
    if send_when:
        line += f" | enviarlo cuando: {send_when}"
    if shortcut.get("already_sent"):
        line += " | ya enviado en este chat"
    return line


def _catalog_text(shortcuts: list[dict]) -> str:
    parts: list[str] = []
    remaining = _CATALOG_KNOWLEDGE_CHARS
    for shortcut in shortcuts:
        notes = str(shortcut.get("ai_notes") or "").strip()
        is_file = shortcut.get("type") in ("image", "document")
        content = str(shortcut.get("content") or "").strip() if is_file else ""
        if remaining <= 0:
            content = ""
        if not content and not notes:
            continue
        label = str(shortcut.get("label") or "").strip() or "Catálogo"
        chunk = f"[{label}]"
        # Las reglas del dueño no entran al recorte: pesan más que el texto leído del archivo.
        if notes:
            chunk += f"\nReglas de este archivo (dadas por el dueño, mandan sobre lo demás):\n{notes}"
        if content:
            chunk += f"\n{content[:remaining]}"
            remaining -= len(content[:remaining])
        parts.append(chunk)
    return "\n\n".join(parts)


def append_shortcuts_instructions(base_prompt: str, shortcuts: list[dict]) -> str:
    if not shortcuts:
        return base_prompt
    lines = [format_shortcut_line(s) for s in shortcuts if s.get("id")]
    if not lines:
        return base_prompt
    catalog_text = _catalog_text(shortcuts)
    catalog_block = _CATALOG_BLOCK.format(catalog_text=catalog_text) if catalog_text else ""
    block = _JSON_REPLY_INSTRUCTION.format(
        shortcut_lines="\n".join(lines), catalog_block=catalog_block
    )
    return base_prompt.rstrip() + "\n" + block


def _sent_key(conversation_id, shortcut_id: str) -> str:
    return f"ai:shortcut_sent:{conversation_id}:{shortcut_id}"


def mark_shortcut_sent(conversation_id, shortcut_id: str) -> None:
    try:
        get_redis().set(
            _sent_key(conversation_id, shortcut_id),
            str(int(time.time())),
            ex=SHORTCUT_SENT_TTL_SECONDS,
        )
    except Exception:
        log.warning("No se pudo marcar atajo enviado conv=%s", conversation_id, exc_info=True)


def shortcut_sent_at(conversation_id, shortcut_id: str) -> Optional[float]:
    try:
        raw = get_redis().get(_sent_key(conversation_id, shortcut_id))
    except Exception:
        return None
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def annotate_sent_shortcuts(shortcuts: list[dict], conversation_id) -> list[dict]:
    annotated = []
    for shortcut in shortcuts:
        item = dict(shortcut)
        sid = str(item.get("id") or "")
        if sid and shortcut_sent_at(conversation_id, sid) is not None:
            item["already_sent"] = True
        annotated.append(item)
    return annotated


def shortcut_ids(shortcuts: list[dict]) -> frozenset[str]:
    return frozenset(str(s.get("id") or "") for s in shortcuts if s.get("id"))


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return " ".join("".join(c for c in decomposed if not unicodedata.combining(c)).lower().split())


_PROMISE_RE = re.compile(
    r"\b(?:te\s+(?:lo|la|los|las)\s+(?:reenvio|vuelvo\s+a\s+(?:enviar|mandar)|envio|mando|comparto|paso|dejo|adjunto)"
    r"|te\s+(?:reenvio|envio|mando|comparto|paso|dejo|adjunto)\s+(?:el|la|los|las|nuestr[oa]s?|mi|una|un)\b"
    r"|te\s+(?:reenvio|envio|mando|comparto|adjunto)(?=\s*(?:$|[.!,]|por\s+aqui|ahora|ya\b|enseguida|de\s+una|de\s+nuevo))"
    r"|aqui\s+(?:tienes|te\s+va|va|esta)"
    r"|ahi\s+(?:te\s+va|va|tienes))"
)
_FILE_WORDS = (
    "menu", "carta", "catalogo", "precio", "servicio", "lista", "foto", "portafolio", "tarifa",
    "pdf", "archivo", "documento", "brochure",
)
# Sin estas palabras, «aquí tienes» o «te paso» puede ser un precio escrito y no un archivo.
_STRICT_FILE_WORDS = ("pdf", "archivo", "documento", "catalogo", "portafolio", "brochure", "carta", "menu")
_SEND_VERB_RE = re.compile(r"reenvio|envio|mando|comparto|paso|adjunto|dejo|vuelvo\s+a\s+(?:enviar|mandar)")
_RESEND_RE = re.compile(
    r"no\s+(?:me\s+)?(?:ha\s+)?(?:lleg|aparec|veo|carg|abr|sale)|de\s+nuevo|otra\s+vez|reenv|nuevamente"
    r"|volver\s+a\s+(?:enviar|mandar)|vuelv[ea]\s+a\s+(?:enviar|mandar)"
    r"|se\s+me\s+borr|no\s+(?:lo|la)\s+encuentro|no\s+me\s+aparece"
    r"|^[\s?¿!.]*\?[\s?¿!.]*$"
)


def _labeled_shortcuts(shortcuts: list[dict], text: str) -> list[dict]:
    text = " " + " ".join(re.findall(r"\w+", text)) + " "
    labeled = []
    for shortcut in shortcuts:
        words = [w for w in re.split(r"\W+", _plain(str(shortcut.get("label") or ""))) if len(w) >= 3]
        if shortcut.get("id") and words and any(f" {w} " in text or f" {w}s " in text for w in words):
            labeled.append(shortcut)
    return labeled


def _first_named(shortcuts: list[dict], text: str) -> Optional[dict]:
    tokens = re.findall(r"\w+", text)
    best: dict[int, list[dict]] = {}
    for shortcut in shortcuts:
        words = {w for w in re.split(r"\W+", _plain(str(shortcut.get("label") or ""))) if len(w) >= 3}
        hits = [i for i, t in enumerate(tokens) if t in words or (t.endswith("s") and t[:-1] in words)]
        if shortcut.get("id") and hits:
            best.setdefault(hits[0], []).append(shortcut)
    if not best:
        return None
    first = best[min(best)]
    return first[0] if len(first) == 1 else None


def infer_promised_shortcut(message: str, client_text: str, shortcuts: list[dict]) -> Optional[str]:
    """La IA a veces dice «te lo envío» y olvida el shortcut_id: el cliente se queda esperando.
    Si promete un envío, adjuntamos el atajo del que se está hablando (si no hay duda de cuál)."""
    promise = _PROMISE_RE.search(_plain(message)) if shortcuts else None
    if promise is None:
        return None
    # «Te comparto el portafolio de baby shower»: lo que se nombra justo después es lo prometido,
    # aunque el chat también hable de otros servicios.
    promised = _first_named(shortcuts, _plain(message)[promise.end(): promise.end() + 80])
    if promised is not None:
        return str(promised["id"])
    text = f"{_plain(message)} {_plain(client_text)}"
    labeled = _labeled_shortcuts(shortcuts, text)
    if len(labeled) == 1:
        return str(labeled[0]["id"])
    if labeled:
        return None
    files = [s for s in shortcuts if s.get("id") and s.get("type") in ("image", "document")]
    if len(files) == 1 and _single_file_matches(files[0], text):
        return str(files[0]["id"])
    return None


_PAYMENT_RE = re.compile(r"\bpag|nequi|daviplata|transfer|consign|bancolombia|\bllave\b|numero de cuenta")

# Abono / reserva: la IA a veces reenvía el PDF del servicio aunque solo preguntaron cómo separar.
_RESERVATION_ADMIN_RE = re.compile(
    r"\babono\b|\banticipos?\b|\bsepara(?:r|cion|ciones|do|da|mos|n)?\b"
    r"|\breserv(?:a|ar|as|arlo|arla|amos)\b|\bformulario\b|\bcontrato\b"
    r"|\bdatos\s+(?:para\s+)?(?:la\s+)?reserv|\bdatos\s+(?:de\s+)?pago\b"
    r"|\bc[oó]mo\s+(?:se\s+)?(?:paga|pago|separ|reserv)"
    r"|\bqu[eé]\s+(?:debo|hay\s+que|se\s+debe|tengo\s+que)\s+(?:dejar|pagar|hacer|enviar)"
    r"|\b(?:tiene|hay|debo|tengo)\s+que\s+dejar\b|\bdejar\s+alg[uú]n"
    r"|\bde\s+cu[aá]nto\s+(?:es\s+)?(?:el\s+)?abono\b|\bcu[aá]nto\s+(?:es\s+)?(?:el\s+)?abono\b"
)
_EXPLICIT_CATALOG_ASK_RE = re.compile(
    r"\bcatalogos?\b|\bportafolios?\b|\bpdf\b|\bbrochure\b|\barchivos?\b"
    r"|\b(?:manda|envia|pasa|comparte)(?:me)?\s+(?:el|la|los|las)?\s*"
    r"(?:pdf|catalogo|portafolio|archivo|opciones|paquetes)"
    r"|\bver\s+(?:el|la|los|las)?\s*(?:pdf|catalogo|portafolio|opciones|paquetes)\b"
)


def asks_reservation_admin(client_text: str) -> bool:
    """True si pregunta por abono/reserva/separar y NO está pidiendo el catálogo/PDF."""
    plain = _plain(client_text)
    if not plain or not _RESERVATION_ADMIN_RE.search(plain):
        return False
    return not bool(_EXPLICIT_CATALOG_ASK_RE.search(plain))


def _document_shortcut(shortcuts: list[dict], shortcut_id: Optional[str]) -> Optional[dict]:
    if not shortcut_id:
        return None
    for shortcut in shortcuts:
        if str(shortcut.get("id")) == str(shortcut_id) and shortcut.get("type") in ATTACHMENT_TYPES:
            return shortcut
    return None


def strip_catalog_on_reservation_ask(
    reply: "AiGeneratedReply", *, client_text: str, shortcuts: list[dict]
) -> "AiGeneratedReply":
    """«¿Hay que dejar abono?» → texto sí; PDF de animación/baby shower no."""
    if not asks_reservation_admin(client_text):
        return reply
    doc = _document_shortcut(shortcuts, reply.shortcut_id)
    if doc is None:
        return reply
    log.info(
        "Pregunta de abono/reserva: se omite PDF/atajo «%s»",
        doc.get("label") or reply.shortcut_id,
    )
    return replace(reply, shortcut_id=None)


def _single_file_matches(shortcut: dict, text: str) -> bool:
    """«Te paso las tarifas» con un solo archivo, que es el de pagar por Nequi: no es eso lo prometido."""
    about = _plain(" ".join(str(shortcut.get(k) or "") for k in ("label", "content", "send_when")))
    if _PAYMENT_RE.search(about) and not _PAYMENT_RE.search(text):
        return False
    return any(w in text for w in _FILE_WORDS)


def unfulfilled_file_choices(message: str, client_text: str, shortcuts: list[dict]) -> list[dict]:
    """Prometió «te envío el PDF» y hay varios archivos sin saber cuál: entre cuáles preguntar."""
    plain = _plain(message)
    promise = _PROMISE_RE.search(plain)
    if promise is None or not _SEND_VERB_RE.search(promise.group(0)):
        return []
    if not any(w in f"{plain} {_plain(client_text)}" for w in _STRICT_FILE_WORDS):
        return []
    files = [s for s in shortcuts if s.get("id") and s.get("type") in ("image", "document")]
    if len(files) < 2:
        return []
    labeled = _labeled_shortcuts(files, f"{plain} {_plain(client_text)}")
    return labeled if len(labeled) >= 2 else files


def file_choice_message(message: str, choices: list[dict]) -> str:
    """Se quita la promesa y se pregunta cuál: mejor una pregunta que un «te lo envío» que nunca llega."""
    names = [str(s.get("label") or "").strip() for s in choices if str(s.get("label") or "").strip()][:6]
    listed = ", ".join(names[:-1]) + f" o {names[-1]}" if len(names) > 1 else names[0]
    kept = [s for s in re.split(r"(?<=[.!?…])\s+", message.strip()) if s and not _PROMISE_RE.search(_plain(s))]
    return " ".join([*kept, f"¿Cuál te envío: {listed}?"]).strip()


PHOTOS_ALL = "todas"
_ALL_WORDS = frozenset({PHOTOS_ALL, "todos", "all"})


def _max_products_per_photo_reply() -> int:
    from app.config import settings

    try:
        return max(1, int(getattr(settings, "ai_max_products_per_photo_reply", 3)))
    except (TypeError, ValueError):
        return 3


def _max_photos_per_product_send() -> int:
    from app.config import settings

    try:
        return max(1, int(getattr(settings, "ai_max_photos_per_product_send", 2)))
    except (TypeError, ValueError):
        return 2
_ALL_RE = re.compile(r"\btod[ao]s\b|\bamb[ao]s\b|\blas\s+dos\b|\blos\s+dos\b|\ben\s+general\b")
_BRAND_REF_PREFIX = "marca:"
# Marcas de máquina / coser: si el cliente pide «catálogo Singer», NUNCA mandar KANSEW/JACK/etc.
_KNOWN_BRANDS = frozenset(
    {
        "singer",
        "kansew",
        "kingter",
        "brother",
        "juki",
        "janome",
        "yamata",
        "milenio",
        "jack",
        "typical",
        "siruba",
        "pegasus",
        "toyota",
        "elna",
        "necchi",
        "zoje",
        "sunstar",
        "rimoldi",
        "kansai",
        "kanse",
        "consew",
    }
)


def brand_photos_ref(brand: str) -> str:
    return f"{_BRAND_REF_PREFIX}{_plain(brand)}"


def parse_brand_photos_ref(ref: Optional[str]) -> Optional[str]:
    if not ref or not str(ref).startswith(_BRAND_REF_PREFIX):
        return None
    brand = _plain(str(ref)[len(_BRAND_REF_PREFIX) :])
    return brand or None


def _mentioned_brand(*texts: str) -> Optional[str]:
    """Primera marca conocida en el texto del cliente/respuesta (p. ej. Singer)."""
    combined = _plain(" ".join(t for t in texts if t))
    if not combined:
        return None
    # Más largas primero: «kansew» antes que «kanse».
    for brand in sorted(_KNOWN_BRANDS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(brand)}\b", combined):
            return brand
    return None


def _products_of_brand(products: list, brand: str) -> list:
    needle = _plain(brand)
    return [p for p in products if needle in _plain(getattr(p, "name", "") or "")]


def _product_matches_brand(product, brand: str) -> bool:
    return brand in _plain(getattr(product, "name", "") or "")

# No solo «foto»: «mostrar la habitación», «cómo es», «ver ambas», «mándame un video».
_ASKS_PHOTO_RE = re.compile(
    r"\bfotos?\b|\bfoticos?\b|\bimagen(?:es)?\b|\bpics?\b|\bvideos?\b"
    r"|\b(?:me\s+)?(?:puedes?\s+)?(?:mostrar|muestrame|muéstrame|muestra)\b"
    r"|\b(?:como|cómo)\s+(?:es|son|se\s+ve(?:n)?)\b"
    r"|\b(?:quiero|puedo|dejame|déjame|para)\s+ver\b"
    r"|\bver\s+(?:la\s+|las\s+|el\s+|los\s+)?(?:habitacion|habitaciones|fotos?|ambas|las\s+dos)"
    # «Si me gustaría verla», «quiero verla», «para verlo»: ver + clítico, sin espacio.
    r"|\b(?:me\s+)?gustar[ií]a\s+ver(?:la|lo|las|los)?\b"
    r"|\b(?:quiero|puedo|dejame|déjame|para|vamos\s+a)\s+ver(?:la|lo|las|los)\b"
    r"|\bver(?:la|lo|las|los)\b"
)
_SHOWS_RE = re.compile(
    r"\bmira\b|\bmire\b|\baqui\s+(?:estan|esta|las|la|van|te\s+va)\b"
    r"|\bte\s+(?:las?|los?)\s+(?:paso|mando|envio|comparto)\b"
)
_OFFERS_PHOTO_RE = re.compile(
    r"\b(?:te\s+)?(?:comparto|mando|envio|paso|muestro)\s+(?:las?\s+)?fotos?\b"
    r"|\bfotos?\s+de\s+la\s+habitacion\b"
)
_PRODUCT_SHOW_RE = re.compile(
    r"\bhabitacion|\bsencilla\b|\bfamiliar\b|\bdoble\b|\bfotos?\b|\b📷"
)


def shows_photos(message: str, client_text: str, recent: tuple[str, ...] = ()) -> bool:
    """El cliente pidió ver el producto (o reclama lo que no le llegó) y la respuesta dice que ahí va.
    `recent`: «¿De cuál quieres fotos?» → «la sencilla»: el pedido quedó un par de mensajes atrás.
    Ojo: un «👇» de pago/Nequi no cuenta salvo que hable de habitación o fotos."""
    reply = _plain(message)
    asked = _plain(client_text)
    showing = bool(
        _SHOWS_RE.search(reply)
        or _PROMISE_RE.search(reply)
        or "👇" in (message or "")
        or _OFFERS_PHOTO_RE.search(reply)
    )
    if not showing:
        return False
    wants = (
        _ASKS_PHOTO_RE.search(asked)
        or (asks_to_resend(client_text) and (_ASKS_PHOTO_RE.search(reply) or showing))
        or any(_ASKS_PHOTO_RE.search(_plain(t)) for t in recent[:4])
    )
    if wants:
        return True
    # «¡Claro! Mira 👇 La Sencilla tiene…» sin que el cliente diga la palabra «foto».
    return bool(_PRODUCT_SHOW_RE.search(reply) or _OFFERS_PHOTO_RE.search(reply))


def _first_mention_pos(text: str, product) -> int:
    """Posición de la primera palabra distintiva del producto (≥4 letras) en el texto plano."""
    plain = _plain(text)
    for word in re.split(r"\W+", _plain(product.name)):
        if len(word) < 4:
            continue
        pos = plain.find(word)
        if pos >= 0:
            return pos
    return 10**9


def _model_keys(text: str) -> set[str]:
    """Referencias de modelo en texto: KS757F, KS-558D4, KT-3200 → ks757f, ks558d4, kt3200."""
    keys: set[str] = set()
    for raw in re.findall(r"[a-z0-9][a-z0-9\-_/]{2,}", _plain(text)):
        if not any(c.isdigit() for c in raw):
            continue
        # Precios / cantidades largas no son modelos.
        digits = "".join(c for c in raw if c.isdigit())
        if raw.replace("-", "").replace("/", "").isdigit() and len(digits) >= 5:
            continue
        keys.add(raw.replace("-", "").replace("/", "").replace("_", ""))
    return keys


def _match_product_by_model(text: str, products: list, *, require_photos: bool = True):
    """Prioriza el código de modelo (KS757F) sobre palabras genéricas (KANSEW, fileteadora).
    `require_photos=False` también encuentra productos sin foto (para no mandar otro parecido)."""
    mentioned = _model_keys(text)
    if not mentioned:
        return None
    hits: list[tuple[int, int, object]] = []
    plain = _plain(text)
    for product in products:
        if require_photos and not getattr(product, "photos", None):
            continue
        overlap = _model_keys(product.name) & mentioned
        if not overlap:
            continue
        strength = max(len(m) for m in overlap)
        # Primera aparición del modelo en el texto (sin guiones).
        pos = min((plain.find(m) for m in overlap if m in plain), default=10**9)
        if pos >= 10**9:
            # El texto trae guiones (ks-757f) y la clave no: buscar fragmento con dígitos.
            pos = _first_mention_pos(text, product)
        hits.append((strength, pos, product))
    if not hits:
        return None
    hits.sort(key=lambda item: (-item[0], item[1]))
    return hits[0][2]


def _named_product_in_thread(
    message: str, client_text: str, products: list, recent: tuple[str, ...] = ()
):
    """Producto nombrado en la respuesta, el pedido o el hilo (con o sin foto)."""
    for text in (message, client_text, *recent):
        if not (text or "").strip():
            continue
        named = _ref_in_text(text, products) or _match_product_by_model(
            text, products, require_photos=False
        )
        if named is not None:
            return named
    return None


_GENERIC_NAME_WORDS = frozenset(
    {"habitacion", "habitaciones", "cuarto", "cuartos", "persona", "personas", "pax"}
)
_NUM_WORDS = {
    "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6,
    "siete": 7, "ocho": 8,
}
_NUM_TOKEN = r"(\d{1,2}|un|uno|una|dos|tres|cuatro|cinco|seis|siete|ocho)"
_PARTY_COUNT_RES = (
    re.compile(rf"\b{_NUM_TOKEN}\s+(?:personas?|adultos?|huespedes?|pax)\b"),
    re.compile(rf"\bsomos\s+{_NUM_TOKEN}\b"),
    # «para dos» sí; «para un fin de semana» / «para una noche» no (por eso sin un/uno/una).
    re.compile(
        r"\bpara\s+(\d{1,2}|dos|tres|cuatro|cinco|seis|siete|ocho)\b(?!\s*(?:noches?|dias?))"
    ),
)
_COUPLE_RE = re.compile(
    r"\bpareja\b|\bnovi[oa]\b|\bespos[oa]\b|\bmarido\b|\bnosotros\s+dos\b|\blos\s+dos\b"
    r"|\bmi\s+y\s+mi\b|\bmi\s+pareja\b|\bmi\s+amig[oa]\b"
)
_SOLO_RE = re.compile(r"\bsolo\s+yo\b|\bsolita\b|\bsolito\b|\bsolo\s+para\s+mi\b|\bpara\s+mi\s+solo\b")
_GROUP_RE = re.compile(r"\bfamilia\b|\bfamiliar\b|\bgrupo\b|\bamigos\b|\bniños\b|\bninos\b|\bhijos\b")


def party_size(text: str) -> Optional[int]:
    """Cuántas personas dice el texto («dos personas», «somos 4», «mi pareja»…). None si no lo dice."""
    plain = _plain(text or "")
    if not plain:
        return None
    found: list[int] = []
    for rx in _PARTY_COUNT_RES:
        for m in rx.finditer(plain):
            tok = m.group(1)
            n = int(tok) if tok.isdigit() else _NUM_WORDS.get(tok)
            if n and 1 <= n <= 20:
                found.append(n)
    if found:
        return max(found)
    if _SOLO_RE.search(plain):
        return 1
    if _COUPLE_RE.search(plain):
        return 2
    if _GROUP_RE.search(plain):
        return 3
    return None


_CAPACITY_RANGE_RE = re.compile(r"\bde\s+(\d{1,2})\s+a\s+(\d{1,2})\s+personas?\b")
_CAPACITY_ONE_RE = re.compile(r"\b(?:para\s+)?(\d{1,2})\s+personas?\b")


def product_capacity(product) -> Optional[tuple[int, int]]:
    """(mín, máx) de personas que dice el nombre o los detalles: «(2 personas)», «de 2 a 4 personas»."""
    for raw in (getattr(product, "name", "") or "", getattr(product, "details", "") or ""):
        plain = _plain(raw)
        m = _CAPACITY_RANGE_RE.search(plain)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            return (min(lo, hi), max(lo, hi))
        m = _CAPACITY_ONE_RE.search(plain)
        if m:
            n = int(m.group(1))
            return (n, n)
    return None


def _product_by_party_size(products: list, *texts: str):
    """Habitación que corresponde al número de personas del cliente (1 → sencilla, 2 → doble,
    3-4 → familiar). Solo si al menos dos productos declaran su capacidad."""
    capacities = [(p, product_capacity(p)) for p in products]
    capacities = [(p, c) for p, c in capacities if c is not None]
    if len(capacities) < 2:
        return None
    size = None
    for text in texts:
        size = party_size(text)
        if size is not None:
            break
    if size is None:
        return None
    fitting = [(p, c) for p, c in capacities if c[0] <= size <= c[1]]
    if fitting:
        # La de rango más ajustado: 2 personas → Doble (2-2) antes que Familiar (2-4).
        fitting.sort(key=lambda item: (item[1][1] - item[1][0], item[1][1]))
        return fitting[0][0]
    # Más gente de la que cabe en cualquiera: la de mayor capacidad.
    return max(capacities, key=lambda item: item[1][1])[0]


def _best_product(text: str, products: list):
    by_model = _match_product_by_model(text, products, require_photos=True)
    if by_model is not None:
        return by_model
    text = " " + " ".join(re.findall(r"\w+", _plain(text))) + " "
    scored = []
    for product in products:
        words = [w for w in re.split(r"\W+", _plain(product.name)) if len(w) >= 3]
        # «habitación» / «personas» están en todas las habitaciones: no distinguen una de otra
        # (antes «para dos personas» le daba punto a la Sencilla «(1 persona)» y ganaba el empate).
        distinctive = [w for w in words if w not in _GENERIC_NAME_WORDS]
        if distinctive:
            words = distinctive
        # Marca genérica sola no debe ganar: muchas KANSEW distintas.
        score = sum(1 for w in words if f" {w} " in text or f" {w}s " in text)
        if score:
            scored.append((score, product))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    top = scored[0][0]
    tied = [p for s, p in scored if s == top]
    if len(tied) == 1:
        return tied[0]
    # Empate (p. ej. dos fileteadoras en la misma cotización): la que aparece primero
    # en el texto — suele ser la recomendación principal antes del «si quiere algo más económico».
    tied.sort(key=lambda p: _first_mention_pos(text, p))
    return tied[0]


def _no_photo_for_product_message(product) -> str:
    name = (getattr(product, "name", None) or "esa referencia").strip()
    return (
        f"Disculpe: {name} no tiene foto cargada por aquí. "
        "Si quiere verla, puede pasar por La Alquería "
        "(Carrera 52c # 41b-22 sur o Carrera 52c # 43-35 sur), L–S 8:00 a.m.–6:00 p.m."
    )


def infer_photo_ref(
    message: str, client_text: str, products: list, recent: tuple[str, ...] = ()
) -> Optional[str]:
    """«¡Claro! Mira 👇» sin photo_ref: el cliente se queda sin las fotos que pidió.
    `recent`: lo último que se habló, del más nuevo al más viejo. Un «fotos» a secas es del
    producto del que se venía hablando.
    Si el modelo nombrado no tiene foto, no se inventa otra (p. ej. KINGTER parecida).
    Si pide catálogo de una marca (Singer), solo fotos de esa marca — nunca todo el inventario."""
    if not shows_photos(message, client_text, recent):
        return None
    with_photos = [p for p in products if p.photos]
    if not with_photos:
        return None
    asked = _plain(client_text)
    brand = _mentioned_brand(client_text) or _mentioned_brand(message)
    if brand:
        brand_photos = [p for p in with_photos if _product_matches_brand(p, brand)]
        if not brand_photos:
            return None
        named = _named_product_in_thread(message, client_text, brand_photos, recent)
        if named is not None:
            return product_ref(named) if getattr(named, "photos", None) else None
        named = _best_product(f"{client_text} {message}", brand_photos)
        if named is not None:
            return product_ref(named)
        # Catálogo / «las Singer»: varias de esa marca, no KANSEW ni JACK.
        if len(brand_photos) == 1:
            return product_ref(brand_photos[0])
        return brand_photos_ref(brand)

    if len(with_photos) > 1 and (
        _ALL_RE.search(asked) or _ALL_RE.search(_plain(message))
    ):
        return PHOTOS_ALL

    named = _named_product_in_thread(message, client_text, products, recent)
    if named is not None:
        if not getattr(named, "photos", None):
            # KS20U53D sin foto ≠ mandar KT-20U53D.
            return None
        return product_ref(named)

    # Sin modelo claro en el hilo: heurística suave (habitaciones / un solo producto).
    # 1) Lo que NOMBRA el cliente («la familiar»); 2) cuántas personas dice (1 → sencilla,
    # 2 → doble, 3-4 → familiar); 3) lo que nombra la respuesta de la IA.
    named = _best_product(client_text, with_photos)
    if named is None:
        named = _product_by_party_size(with_photos, client_text, *recent[:4], message)
    if named is None:
        named = _best_product(f"{client_text} {message}", with_photos)
    if named is None:
        for text in recent:
            named = _best_product(text, with_photos)
            if named is not None:
                break
    if named is None and len(with_photos) == 1:
        named = with_photos[0]
    if named is None and len(with_photos) > 1 and (
        _ALL_RE.search(asked) or re.search(r"\bhabitaciones\b|\blas\s+(?:fotos|imagenes)\b", asked)
    ):
        # «Ver ambas / todas / las habitaciones»: mandar todas. «¿Tienes fotos?» a secas → preguntar cuál.
        return PHOTOS_ALL
    return product_ref(named) if named is not None else None


def _narrow_photo_ref_to_asked_brand(
    reply: "AiGeneratedReply",
    *,
    client_text: str,
    products: list,
    recent: tuple[str, ...] = (),
) -> "AiGeneratedReply":
    """«Catálogo Singer» + photo_ref=todas → solo Singer. Nunca KANSEW/JACK por error."""
    brand = _mentioned_brand(client_text)
    if not brand:
        return reply
    brand_products = _products_of_brand(products, brand)
    brand_with_photos = [p for p in brand_products if getattr(p, "photos", None)]
    if not brand_with_photos:
        if reply.photo_ref:
            log.info("Cliente pidió marca %s sin fotos; se quita adjunto", brand)
            return replace(reply, photo_ref=None)
        return reply

    ref = reply.photo_ref
    brand_ref = parse_brand_photos_ref(ref)
    if brand_ref == brand:
        return reply

    wrong = False
    if ref == PHOTOS_ALL or ref in _ALL_WORDS:
        wrong = True
    elif brand_ref and brand_ref != brand:
        wrong = True
    elif ref and ref not in _ALL_WORDS and not brand_ref:
        by_ref = {product_ref(p): p for p in products}
        attached = by_ref.get(ref)
        if attached is not None and not _product_matches_brand(attached, brand):
            wrong = True
        elif attached is None:
            wrong = True

    if not wrong and ref:
        return reply

    # «Catálogo / ver las Singer»: varias de la marca. Un solo modelo solo si pidió ese.
    catalog_ask = bool(
        re.search(r"\bcatalog(?:o|os)?\b|\blas\s+\w+\s+que\s+tienen\b", _plain(client_text))
        or re.search(r"\bcomparto\s+las\s+" + re.escape(brand), _plain(reply.message))
    )
    if catalog_ask and len(brand_with_photos) > 1:
        log.info("Fotos limitadas a marca %s (%s productos, pedido catálogo)", brand, len(brand_with_photos))
        return replace(reply, photo_ref=brand_photos_ref(brand))

    named = _named_product_in_thread(reply.message, client_text, brand_products, recent)
    if named is not None and getattr(named, "photos", None):
        log.info("Fotos limitadas a marca %s → modelo %s", brand, named.name)
        return replace(reply, photo_ref=product_ref(named))
    if len(brand_with_photos) == 1:
        return replace(reply, photo_ref=product_ref(brand_with_photos[0]))
    log.info("Fotos limitadas a marca %s (%s productos)", brand, len(brand_with_photos))
    return replace(reply, photo_ref=brand_photos_ref(brand))


_REF_RE = re.compile(r"\b(?:ref(?:erencia)?\.?\s*[:=#]?\s*)?([0-9a-f]{8})\b", re.IGNORECASE)


def _ref_in_text(text: str, products: list):
    refs = {product_ref(p): p for p in products}
    for match in _REF_RE.finditer(text or ""):
        product = refs.get(match.group(1).lower())
        if product is not None:
            return product
    return None


def without_internal_refs(message: str, products: list) -> str:
    """La ref es para la IA: «Ropa Unisex (ref df984011)» no le dice nada al cliente."""
    refs = {product_ref(p) for p in products}
    if not refs:
        return message
    cleaned = re.sub(
        r"\s*\(\s*(?:ref(?:erencia)?\.?\s*[:=#]?\s*)?([0-9a-f]{8})\s*\)|\s*\bref(?:erencia)?\.?\s*[:=#]?\s*([0-9a-f]{8})\b",
        lambda m: "" if (m.group(1) or m.group(2) or "").lower() in refs else m.group(0),
        message,
        flags=re.IGNORECASE,
    )
    return re.sub(r" +([,.;:!?])", r"\1", cleaned)


def photo_choice_message(products: list) -> str:
    """Pidió fotos y no queda claro de cuál: preguntar antes que decir «Mira 👇» y no mandar nada."""
    names = [p.name for p in products if p.photos][:6]
    listed = ", ".join(names[:-1]) + f" o {names[-1]}" if len(names) > 1 else names[0]
    return f"¡Claro! ¿De cuál quieres ver fotos: {listed}? 📸"


def _photo_ref_matches_named_model(
    photo_ref: Optional[str],
    message: str,
    products: list,
    *,
    client_text: str = "",
    recent: tuple[str, ...] = (),
) -> bool:
    """True si el adjunto es el mismo modelo que nombra el hilo (o el hilo no nombra modelo)."""
    if not photo_ref or photo_ref == PHOTOS_ALL:
        return True
    brand = parse_brand_photos_ref(photo_ref)
    if brand:
        named = _named_product_in_thread(message, client_text, products, recent)
        if named is None:
            return True
        return _product_matches_brand(named, brand)
    named = _named_product_in_thread(message, client_text, products, recent)
    if named is None:
        return True
    return product_ref(named) == photo_ref


def attach_promised_media(
    reply: "AiGeneratedReply",
    *,
    client_text: str,
    products: list,
    shortcuts: list[dict],
    recent: tuple[str, ...] = (),
) -> "AiGeneratedReply":
    """«Mira 👇» o «te lo envío» sin adjunto: se adjunta lo prometido o se pregunta cuál.
    Si la IA nombra KS20U53D sin foto, NO se manda la KINGTER parecida.
    Si pide catálogo de una marca, no se manda el inventario entero (todas las marcas).
    Si pregunta abono/reserva, no se reenvía el PDF del servicio."""
    reply = strip_catalog_on_reservation_ask(reply, client_text=client_text, shortcuts=shortcuts)
    reply = _narrow_photo_ref_to_asked_brand(
        reply, client_text=client_text, products=products, recent=recent
    )
    named = _named_product_in_thread(reply.message, client_text, products, recent)

    if named is not None and not getattr(named, "photos", None):
        # Modelo claro pero sin foto: quitar adjunto erróneo y no prometer 👇 vacío.
        if reply.photo_ref or shows_photos(reply.message, client_text, recent):
            log.info(
                "Producto %s sin foto; no se adjunta otro modelo parecido",
                named.name,
            )
            return replace(reply, photo_ref=None, message=_no_photo_for_product_message(named))

    if (
        reply.photo_ref
        and reply.photo_ref != PHOTOS_ALL
        and not parse_brand_photos_ref(reply.photo_ref)
        and products
        and not _photo_ref_matches_named_model(
            reply.photo_ref,
            reply.message,
            products,
            client_text=client_text,
            recent=recent,
        )
    ):
        if named is not None and getattr(named, "photos", None):
            log.info(
                "IA adjuntó foto de otro producto; se corrige al modelo del hilo (%s)",
                named.name,
            )
            reply = replace(reply, photo_ref=product_ref(named))
        else:
            log.info("IA adjuntó foto que no coincide con el modelo hablado; se quita")
            reply = replace(reply, photo_ref=None)

    if reply.photo_ref is None and reply.shortcut_id is None and shows_photos(reply.message, client_text, recent):
        shown = infer_photo_ref(reply.message, client_text, products, recent)
        if shown:
            log.info("IA dijo que mostraba fotos sin photo_ref; se adjuntan")
            return replace(reply, photo_ref=shown)
        if named is not None and not getattr(named, "photos", None):
            return replace(reply, message=_no_photo_for_product_message(named))
        if any(p.photos for p in products):
            log.info("IA dijo que mostraba fotos sin decir de cuál; se pregunta")
            return replace(reply, message=photo_choice_message(products))
    if reply.shortcut_id is None and reply.photo_ref is None:
        if asks_reservation_admin(client_text):
            # No inferir PDF de «animación» solo porque el texto habla del paquete al explicar el abono.
            return reply
        named_file = shortcut_named_by_file(reply.message, shortcuts)
        if named_file:
            log.info("IA escribió el nombre del archivo sin adjuntarlo; se adjunta")
            return replace(reply, shortcut_id=named_file)
        promised = infer_promised_shortcut(reply.message, client_text, shortcuts)
        if promised:
            log.info("IA prometió un atajo sin adjuntarlo; se adjunta")
            return replace(reply, shortcut_id=promised)
        if asks_to_resend(client_text):
            sent_docs = [
                s
                for s in shortcuts
                if s.get("already_sent") and s.get("type") == "document" and s.get("id")
            ]
            if len(sent_docs) == 1:
                log.info("Cliente pidió reenviar el PDF; se adjunta el que ya tenía")
                return replace(reply, shortcut_id=str(sent_docs[0]["id"]))
        choices = unfulfilled_file_choices(reply.message, client_text, shortcuts)
        if choices:
            log.info("IA prometió un archivo sin decir cuál; se pregunta")
            return replace(reply, message=file_choice_message(reply.message, choices))
    return reply


def asks_to_resend(client_text: str) -> bool:
    """«No me llegó», «mándamelo de nuevo», «???»: el cliente no tiene lo que le prometimos."""
    return bool(_RESEND_RE.search(_plain(client_text)))


def without_copied_file_marker(message: str) -> str:
    from app.application.messaging.message_service import without_copied_file_marker as _strip

    return _strip(message)


def shortcut_named_by_file(message: str, shortcuts: list[dict]) -> Optional[str]:
    """Si el texto trae el nombre exacto de un PDF del negocio, ese es el archivo a enviar."""
    plain = _plain(message)
    if not plain:
        return None
    hits = []
    for shortcut in shortcuts:
        if shortcut.get("type") not in ATTACHMENT_TYPES or not shortcut.get("id"):
            continue
        file_name = _plain(str(shortcut.get("file_name") or ""))
        if file_name and len(file_name) >= 8 and file_name in plain:
            hits.append(shortcut)
    if len(hits) == 1:
        return str(hits[0]["id"])
    return None


FLOW_DOC_PREFIX = "flowdoc:"


def flow_document_shortcuts(db: Session, tenant_id) -> list[dict]:
    """PDFs que el negocio subió directo a un flujo, no como atajo."""
    from app.application.ai.ai_flow_service import get_flows

    prefix = f"assets/{tenant_id}/"
    found: list[dict] = []
    seen: set[str] = set()
    for flow in get_flows(db, tenant_id):
        for step in flow.get("steps") or []:
            if not isinstance(step, dict) or step.get("type") != "document":
                continue
            path = str(step.get("path") or "")
            if not path.startswith(prefix) or path in seen:
                continue
            seen.add(path)
            name = str(step.get("file_name") or "catalogo.pdf")
            found.append(
                {
                    "id": FLOW_DOC_PREFIX + path,
                    "type": "document",
                    "file_path": path,
                    "file_name": name,
                    "label": name,
                }
            )
    return found


def find_flow_document(db: Session, tenant_id, shortcut_id: str) -> Optional[dict]:
    if not str(shortcut_id or "").startswith(FLOW_DOC_PREFIX):
        return None
    for item in flow_document_shortcuts(db, tenant_id):
        if item["id"] == shortcut_id:
            return item
    return None


def last_sent_document_name(db: Session, conversation_id) -> Optional[str]:
    """El último PDF que sí salió como archivo. Esos envíos quedan guardados como «📄 nombre»."""
    from app.domain.entities.enums import MessageDirection

    row = (
        db.query(Message.body)
        .filter(
            Message.conversation_id == conversation_id,
            Message.direction == MessageDirection.OUT.value,
            Message.body.like("📄 %"),
        )
        .order_by(Message.created_at.desc())
        .first()
    )
    if not row or not row[0]:
        return None
    return row[0].split("\n", 1)[0][2:].strip() or None


def resolve_document_resend(
    db: Session,
    *,
    tenant_id,
    conversation_id,
    client_text: str,
    shortcuts: list[dict],
) -> Optional[str]:
    """Si piden el archivo otra vez, elige cuál: el que nombran, o el último que sí se envió."""
    documents = [
        s for s in shortcuts if s.get("type") == "document" and s.get("id")
    ] + flow_document_shortcuts(db, tenant_id)
    if not documents:
        return None
    named = _labeled_shortcuts(documents, client_text)
    if len(named) == 1:
        return str(named[0]["id"])
    last_name = _plain(last_sent_document_name(db, conversation_id) or "")
    if last_name:
        hits = [s for s in documents if _plain(str(s.get("file_name") or "")) == last_name]
        if len(hits) == 1:
            return str(hits[0]["id"])
    if len(documents) == 1:
        return str(documents[0]["id"])
    return None


def wants_photos_again(client_text: str, reply: "AiGeneratedReply", *, conversation_id, asked_at: float) -> bool:
    """«No me llegó», o vuelve a pedir las fotos después de recibirlas: salen otra vez.
    Un reintento de la misma respuesta no las repite."""
    if asks_to_resend(client_text):
        return True
    if not (reply.photo_ref and _ASKS_PHOTO_RE.search(_plain(client_text))):
        return False
    sent_at = photos_sent_at(conversation_id, reply.photo_ref)
    if reply.photo_ref == PHOTOS_ALL:
        # Pidió verlas todas: también las que ya vio sueltas, salvo que esto sea un reintento.
        return sent_at is None or sent_at < asked_at
    return sent_at is not None and sent_at < asked_at


ATTACHMENT_ONLY_TEXT = "Aquí te lo comparto."


def _strip_json_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def parse_ai_reply(
    raw: str,
    *,
    valid_ids: frozenset[str],
    valid_book_keys: frozenset[tuple[str, str, str]] | None = None,
    valid_photo_refs: frozenset[str] = frozenset(),
    valid_flow_ids: frozenset[str] = frozenset(),
    allow_empty: bool = False,
) -> AiGeneratedReply:
    from app.application.ai.ai_appointment_service import parse_book_slot

    text = (raw or "").strip()
    if not text:
        return AiGeneratedReply(message="")

    book_keys = valid_book_keys or frozenset()
    data = _load_reply_json(_strip_json_fence(text))
    if data is None:
        # JSON roto: nunca mandarle llaves y comillas al cliente, solo el texto del mensaje.
        salvaged = _salvage_message(text)
        if salvaged is None and _looks_like_json(text):
            return AiGeneratedReply(message="")
        return AiGeneratedReply(message=salvaged or text)

    message = str(data.get("message") or data.get("reply") or "").strip()
    flow_id = str(data.get("flow_id") or "").strip()
    flow_id = flow_id if flow_id in valid_flow_ids else None

    raw_sid = data.get("shortcut_id")
    shortcut_id: Optional[str] = None
    if raw_sid is not None:
        sid = str(raw_sid).strip()
        if sid and sid.lower() not in {"null", "none"} and sid in valid_ids:
            shortcut_id = sid
    if not message and shortcut_id and not flow_id:
        # Sin texto el adjunto no sale: el envío arranca por el mensaje.
        message = ATTACHMENT_ONLY_TEXT
    if not message and not (flow_id or allow_empty):
        # Nunca mandarle el JSON al cliente: vacío cuenta como «no respondió» y se reintenta.
        return AiGeneratedReply(message="")

    book_slot = parse_book_slot(data.get("book_slot"), valid_keys=book_keys)
    move_slot = parse_book_slot(data.get("move_slot"), valid_keys=book_keys)
    cancel_slot = data.get("cancel_slot") is True
    stage = str(data.get("stage") or "").strip().lower()
    if stage not in STAGE_RANK:
        stage = STAGE_CHATTING

    return AiGeneratedReply(
        message=message,
        shortcut_id=shortcut_id,
        book_slot=book_slot,
        move_slot=move_slot,
        cancel_slot=cancel_slot,
        stage=stage,
        order=parse_order(data.get("order")),
        missing=clean_topic(data.get("missing")),
        photo_ref=_photo_ref(data.get("photo_ref"), valid_photo_refs),
        chosen=_chosen(data.get("chosen")),
        flow_id=flow_id,
        notes=parse_notes(data.get("notes")),
    )


def _chosen(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = " ".join(raw.split())
    return "" if text.lower() in {"null", "none", "ninguno"} else text[:120]


def _photo_ref(raw: Any, valid: frozenset[str]) -> Optional[str]:
    ref = str(raw or "").strip().lower().removeprefix("ref=")
    brand = parse_brand_photos_ref(ref)
    if brand and valid:
        return brand_photos_ref(brand)
    if ref in _ALL_WORDS and valid:
        return PHOTOS_ALL
    return ref if ref in valid else None


# El modelo a veces escribe «\S» donde quería «\n\nS»: JSON inválido que tumbaba toda la respuesta.
_INVALID_ESCAPE_RE = re.compile(r'\\(?=[^"\\/bfnrtu])')


def _repair_escapes(text: str) -> str:
    return _INVALID_ESCAPE_RE.sub(r"\\n", text)


def _looks_like_json(text: str) -> bool:
    stripped = _strip_json_fence(text)
    return stripped.startswith("{") or '"message"' in stripped


def _load_reply_json(candidate: str) -> Optional[dict]:
    attempts = [candidate]
    start, end = candidate.find("{"), candidate.rfind("}")
    if 0 <= start < end:
        attempts.append(candidate[start : end + 1])
    attempts += [_repair_escapes(a) for a in attempts]
    for attempt in attempts:
        try:
            data = json.loads(attempt, strict=False)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _salvage_message(text: str) -> Optional[str]:
    match = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"', text, re.DOTALL)
    if not match:
        return None
    for body in (match.group(1), _repair_escapes(match.group(1))):
        try:
            return json.loads(f'"{body}"', strict=False).strip() or None
        except json.JSONDecodeError:
            continue
    return None


def send_shortcut_content(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    shortcut: dict,
    source: str,
    caption: str = "",
) -> Message:
    kind = shortcut.get("type")
    if kind == "image":
        message = send_image_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            image_path=str(shortcut["image_path"]),
            caption=caption,
            source=source,
        )
    elif kind == "document":
        message = send_document_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            file_path=str(shortcut["file_path"]),
            file_name=str(shortcut.get("file_name") or "catalogo.pdf"),
            source=source,
            caption=caption,
        )
    else:
        message = send_text_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            text=str(shortcut["text"]),
            source=source,
            verbatim=True,
        )
    if shortcut.get("id"):
        mark_shortcut_sent(message.conversation_id, str(shortcut["id"]))
    return message


def send_bot_shortcut(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    shortcut: dict,
    caption: str = "",
) -> None:
    from app.domain.entities.enums import MessageSource

    send_shortcut_content(
        db,
        tenant=tenant,
        session=session,
        conversation=conversation,
        shortcut=shortcut,
        source=MessageSource.BOT.value,
        caption=caption,
    )


def send_reply_with_shortcut(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    reply: AiGeneratedReply,
    allow_resend: bool = False,
) -> None:
    """Envía mensaje de la IA y atajo opcional — sin cerrar venta ni agendar."""
    from app.application.ai.ai_flow_service import send_flow
    from app.domain.entities.enums import MessageSource

    if reply.flow_id:
        send_flow(db, tenant=tenant, session=session, conversation=conversation, flow_id=reply.flow_id)
    text = reply.message.strip()
    if not text:
        return

    from app.application.messaging.message_service import is_media_placeholder_text

    # La IA a veces copia "[audio]" / "[image]" del historial; eso no es una nota de voz real.
    if is_media_placeholder_text(text):
        log.warning(
            "IA quiso enviar placeholder de media como texto; se omite conv=%s body=%r",
            conversation.id,
            text[:40],
        )
        text = ""
        if not reply.shortcut_id and not reply.photo_ref and not reply.flow_id:
            return

    shortcut = (
        _shortcut_to_send(db, tenant=tenant, conversation=conversation, reply=reply, allow_resend=allow_resend)
        if reply.shortcut_id
        else None
    )
    if not text and shortcut is None and not reply.photo_ref:
        return
    if shortcut is not None and shortcut.get("type") in ATTACHMENT_TYPES and text and len(text) <= CAPTION_MAX_CHARS:
        # Texto y archivo en un solo mensaje: la mitad de envíos, y el mismo PDF tras el mismo texto
        # cientos de veces al día es lo que WhatsApp marca como envío automático.
        mark_customer_messages_read(db, session=session, conversation=conversation)
        send_bot_shortcut(
            db, tenant=tenant, session=session, conversation=conversation, shortcut=shortcut, caption=text
        )
        log.info("IA envió atajo con su texto tenant=%s conv=%s label=%s", tenant.id, conversation.id, shortcut.get("label"))
    else:
        if text:
            send_text_message(
                db,
                tenant=tenant,
                session=session,
                conversation=conversation,
                text=text,
                source=MessageSource.BOT.value,
            )
        if shortcut is not None:
            _send_reply_shortcut(db, tenant=tenant, session=session, conversation=conversation, shortcut=shortcut)
    brand = parse_brand_photos_ref(reply.photo_ref)
    if reply.photo_ref == PHOTOS_ALL:
        send_all_product_photos(
            db, tenant=tenant, session=session, conversation=conversation, allow_resend=allow_resend
        )
    elif brand:
        send_all_product_photos(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            allow_resend=allow_resend,
            brand=brand,
        )
    elif reply.photo_ref:
        send_product_photos(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            ref=reply.photo_ref,
            allow_resend=allow_resend,
        )


def send_all_product_photos(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    allow_resend: bool = False,
    brand: Optional[str] = None,
) -> int:
    """«Muéstrame todas»: las fotos de cada producto con fotos, cada uno con su nombre y precio.
    Con `brand` (p. ej. singer): solo esa marca — no mezclar KANSEW/JACK en un pedido Singer."""
    products = list_products(db, tenant.id)
    if brand:
        products = _products_of_brand(products, brand)
    with_photos = [p for p in products if p.photos][:_max_products_per_photo_reply()]
    sent = sum(
        send_product_photos(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            ref=product_ref(product),
            allow_resend=allow_resend,
        )
        for product in with_photos
    )
    if sent:
        key_ref = brand_photos_ref(brand) if brand else PHOTOS_ALL
        try:
            get_redis().set(
                _photos_sent_key(conversation.id, key_ref), str(time.time()), ex=SHORTCUT_RESEND_GUARD_SECONDS
            )
        except Exception:
            pass
    return sent


def _photos_sent_key(conversation_id, ref: str) -> str:
    return f"ai:product_photos_sent:{conversation_id}:{ref}"


def photos_sent_at(conversation_id, ref: str) -> Optional[float]:
    try:
        raw = get_redis().get(_photos_sent_key(conversation_id, ref))
        return float(raw) if raw is not None else None
    except Exception:
        return None


def send_product_photos(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    ref: str,
    allow_resend: bool = False,
) -> int:
    """Las fotos del producto, la primera con nombre y precio. Devuelve cuántas salieron."""
    from app.domain.entities.enums import MessageSource

    product = find_by_ref(list_products(db, tenant.id), ref)
    if product is None or not product.photos:
        return 0
    key = _photos_sent_key(conversation.id, ref)
    try:
        recently = get_redis().exists(key)
    except Exception:
        recently = False
    if recently and not allow_resend:
        log.info("Fotos ya enviadas hace poco, no se reenvían conv=%s ref=%s", conversation.id, ref)
        return 0
    sent = 0
    paths = list(product.photos)[:_max_photos_per_product_send()]
    for index, path in enumerate(paths):
        try:
            send_image_message(
                db,
                tenant=tenant,
                session=session,
                conversation=conversation,
                image_path=str(path),
                caption=photo_caption(product) if index == 0 else "",
                source=MessageSource.BOT.value,
            )
            sent += 1
        except Exception:
            log.exception("Error enviando foto de producto conv=%s ref=%s", conversation.id, ref)
    if sent:
        try:
            get_redis().set(key, str(time.time()), ex=SHORTCUT_RESEND_GUARD_SECONDS)
        except Exception:
            pass
        log.info("IA envió %s fotos de %s conv=%s", sent, product.name, conversation.id)
    return sent


def _shortcut_to_send(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    reply: AiGeneratedReply,
    allow_resend: bool,
) -> Optional[dict]:
    shortcut = find_shortcut(db, tenant.id, reply.shortcut_id) or find_flow_document(
        db, tenant.id, reply.shortcut_id or ""
    )
    if shortcut is None:
        log.warning(
            "IA pidió atajo inexistente tenant=%s shortcut_id=%s",
            tenant.id,
            reply.shortcut_id,
        )
        return None

    sent_at = shortcut_sent_at(conversation.id, reply.shortcut_id)
    # Un PDF o foto repetido al cerrar la venta confunde: ya lo tiene, salvo que pida que se lo reenvíen.
    guard = SHORTCUT_SENT_TTL_SECONDS if shortcut.get("type") in ATTACHMENT_TYPES else SHORTCUT_RESEND_GUARD_SECONDS
    if not allow_resend and sent_at is not None and time.time() - sent_at < guard:
        log.info(
            "Atajo ya enviado hace poco, no se reenvía conv=%s shortcut=%s",
            conversation.id,
            reply.shortcut_id,
        )
        return None
    return shortcut


def _send_reply_shortcut(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    shortcut: dict,
) -> None:
    try:
        send_bot_shortcut(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            shortcut=shortcut,
        )
        log.info(
            "IA envió atajo tenant=%s conv=%s label=%s",
            tenant.id,
            conversation.id,
            shortcut.get("label"),
        )
    except Exception:
        log.exception(
            "Error enviando atajo IA conv=%s shortcut=%s",
            conversation.id,
            shortcut.get("id"),
        )
