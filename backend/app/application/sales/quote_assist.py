"""Arma una cotización a partir de lo que pide el negocio, con precios del inventario."""

from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Optional

from app.domain.entities import Product

_PRICE = re.compile(
    r"(?:a|por|vale|precio)?\s*\$?\s*(\d{1,3}(?:\.\d{3})+|\d{4,9})",
    re.IGNORECASE,
)
_CLIENT = re.compile(
    r"(?:para|cliente)\s+([A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ]+(?:\s+[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ]+){0,3})",
    re.IGNORECASE,
)
_SALE_PREFIX = re.compile(
    r"^(?:"
    r"(?:le|les|te|me|nos)\s+"
    r")?(?:"
    r"vend[ií]|vendimos|cobr[eé]|cobramos|cotiz[eé]|cotizamos|factur[eé]|"
    r"hice|hicimos|necesito(?:\s+cotizar)?|quiero(?:\s+cotizar)?|"
    r"cotiza(?:r|me)?|arma(?:r)?|haz(?:me)?(?:\s+una)?(?:\s+cotizaci[oó]n)?(?:\s+de)?"
    r")\b[\s,:-]*",
    re.IGNORECASE,
)
_LEAD_QTY = re.compile(r"^\d{1,4}\s+")
_TRAIL_QTY = re.compile(r"\s+\d{1,4}$")
_QTY_WORDS = {
    "un": 1,
    "una": 1,
    "uno": 1,
    "dos": 2,
    "tres": 3,
    "cuatro": 4,
    "cinco": 5,
    "seis": 6,
    "siete": 7,
    "ocho": 8,
    "nueve": 9,
    "diez": 10,
}
_WORD_QTY = re.compile(
    r"^(?:un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b\s*",
    re.IGNORECASE,
)
_ARTICLE = re.compile(r"^(?:el|la|los|las)\s+", re.IGNORECASE)
_BAD_NAME = re.compile(
    r"\b(?:vend[ií]|vendimos|cobr[eé]|cobramos|cotiz[eé]|factur[eé]|le|les)\b",
    re.IGNORECASE,
)


def _digits(raw: str) -> int:
    return int(re.sub(r"\D", "", raw) or "0")


def _plain(text: str) -> str:
    table = str.maketrans("áéíóúüñÁÉÍÓÚÜÑ", "aeiouunAEIOUUN")
    return text.translate(table).lower()


def _key(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text or "")
    plain = "".join(char for char in plain if not unicodedata.combining(char)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", plain))


_MATCH_STOP = frozenset(
    "de del la el los las un una unos unas y o a en con para por que al lo le les "
    "cotiza cotizar cotizame vende vendi vendio vendimos cobre".split()
)
_CODE = re.compile(
    r"\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b|\b(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{3,}\b"
)


def _codes(product: Product) -> list[str]:
    blob = f"{product.name or ''} {getattr(product, 'details', '') or ''}"
    found = []
    for match in _CODE.finditer(blob):
        code = _key(match.group(0))
        if code and code not in found:
            found.append(code)
    return found


def _product_match(text: str, products: list[Product]) -> Optional[Product]:
    """Reconoce el nombre del inventario, una parte única o el código del producto."""
    key = f" {_key(text)} "
    if not key.strip() or not products:
        return None
    named = []
    for product in products:
        name = _key(product.name or "")
        if name and f" {name} " in key:
            named.append(product)
    if named:
        named.sort(key=lambda item: len(_key(item.name or "")), reverse=True)
        longest = len(_key(named[0].name or ""))
        top = [item for item in named if len(_key(item.name or "")) == longest]
        return top[0] if len(top) == 1 else None

    coded = []
    for product in products:
        if any(code and f" {code} " in key for code in _codes(product)):
            coded.append(product)
    if len(coded) == 1:
        return coded[0]
    if len(coded) > 1:
        return None

    spoken = {word for word in _key(text).split() if word not in _MATCH_STOP and not word.isdigit()}
    scored = []
    for product in products:
        tokens = [
            word
            for word in _key(product.name or "").split()
            if word not in _MATCH_STOP and not word.isdigit() and len(word) >= 3
        ]
        hits = [word for word in tokens if word in spoken]
        if len(hits) >= 2 or (len(tokens) == 1 and len(hits) == 1 and len(hits[0]) >= 4):
            scored.append((len(hits), len(hits) / len(tokens), product))
        elif len(hits) == 1 and len(hits[0]) >= 5 and sum(
            1 for other in products if hits[0] in _key(other.name or "").split()
        ) == 1:
            scored.append((1, 1, product))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    best_hits, best_cover, _best = scored[0]
    top = [product for hits, cover, product in scored if hits == best_hits and cover == best_cover]
    return top[0] if len(top) == 1 else None


def _name_numbers(product: Optional[Product]) -> set[int]:
    if product is None:
        return set()
    blob = f"{product.name or ''} {' '.join(_codes(product))}"
    return {int(number) for number in re.findall(r"\d+", blob)}


def _price_in(piece: str, product: Optional[Product]) -> Optional[re.Match[str]]:
    blocked = _name_numbers(product)
    for match in _PRICE.finditer(piece):
        amount = _digits(match.group(1))
        marked = bool(re.search(r"(?:a|por|vale|precio|\$)", match.group(0), re.IGNORECASE)) or "." in match.group(1)
        if amount in blocked and not marked:
            continue
        return match
    return None


def _without_sale(text: str) -> str:
    value = " ".join((text or "").split())
    for _ in range(4):
        nxt = _SALE_PREFIX.sub("", value).strip(" ,.-")
        nxt = re.sub(r"^(?:cotiza(?:r|me)?|para)\s+", "", nxt, flags=re.IGNORECASE).strip(" ,.-")
        if nxt == value:
            break
        value = nxt
    return value


def _qty_in(body: str) -> int:
    probe = _without_sale(body)
    lead = re.match(r"^(\d{1,4})\b", probe)
    if lead:
        return max(1, int(lead.group(1)))
    trail = re.search(r"\b(\d{1,4})\s*$", probe)
    if trail and not re.search(r"\d", probe[: trail.start()]):
        return max(1, int(trail.group(1)))
    word = re.match(
        r"^(un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b",
        probe,
        re.IGNORECASE,
    )
    if word:
        return _QTY_WORDS[word.group(1).lower()]
    return 1


def clean_line_name(raw: str, client: str = "") -> str:
    """Deja solo el producto o servicio. Quita 'le vendí', la cantidad y el artículo."""
    name = _without_sale(raw)
    if client and name.lower().startswith(client.lower()):
        name = name[len(client) :].strip(" ,")
        name = _without_sale(name)
    for _ in range(3):
        nxt = _LEAD_QTY.sub("", name).strip(" ,.-")
        nxt = _TRAIL_QTY.sub("", nxt).strip(" ,.-")
        nxt = _WORD_QTY.sub("", nxt).strip(" ,.-")
        nxt = _ARTICLE.sub("", nxt).strip(" ,.-")
        nxt = re.sub(r"\s+(?:por|a|de)$", "", nxt, flags=re.IGNORECASE).strip(" ,.-")
        if nxt == name:
            break
        name = nxt
    if client:
        name = re.sub(rf"\s+para\s+{re.escape(client)}\s*$", "", name, flags=re.IGNORECASE).strip(" ,.-")
    name = " ".join(name.split())
    if not name or _BAD_NAME.search(name):
        return ""
    return (name[:1].upper() + name[1:])[:120]


def _name_fits(source: str, proposed: str) -> bool:
    src = _plain(source)
    prop = _plain(proposed)
    if not prop or _BAD_NAME.search(proposed) or re.search(r"\d{3,}", prop):
        return False
    tokens = re.findall(r"[a-z]{3,}", prop)
    if not tokens:
        return False
    words = re.findall(r"[a-z]{3,}", src)
    hits = 0
    for token in tokens:
        if token in src or any(SequenceMatcher(None, token, word).ratio() >= 0.84 for word in words):
            hits += 1
    return hits == len(tokens)


def parse_quote_request(text: str, products: list[Product]) -> dict[str, Any]:
    """Lee una frase clara: cliente, cantidades y precios. No inventa un precio."""
    clean = " ".join((text or "").split())
    if not clean:
        raise ValueError("Escribe qué hay que cotizar.")
    client = ""
    found = _CLIENT.search(clean)
    if found:
        client = found.group(1).strip()
    chunks = re.split(r"\s+(?:y|e)\s+|[,;]", clean)
    items: list[dict[str, Any]] = []
    for chunk in chunks:
        piece = chunk.strip()
        if not piece:
            continue
        product = _product_match(
            re.sub(rf"\bpara\s+{re.escape(client)}\b", " ", piece, flags=re.IGNORECASE) if client else piece,
            products,
        )
        price_match = _price_in(piece, product)
        price = _digits(price_match.group(1)) if price_match else 0
        if product and not price:
            price = int(product.price_cop or 0)
        if not price:
            continue
        body = piece[: price_match.start()].strip(" ,:-") if price_match else piece
        qty_source = body
        if product:
            qty_source = re.sub(re.escape(product.name or ""), " ", qty_source, flags=re.IGNORECASE)
            for code in _codes(product):
                qty_source = re.sub(re.escape(code), " ", qty_source, flags=re.IGNORECASE)
        qty = _qty_in(qty_source or body)
        name = (product.name or "").strip() if product else clean_line_name(body, client)
        if not name:
            name = clean_line_name(body, client) or "Servicio"
        items.append({"name": name[:120], "qty": qty, "unit_price_cop": price, "detail": ""})
    if not items:
        raise ValueError("No encontré un precio. Escríbelo, o cárgalo antes en Inventario.")
    return {"client_name": client, "items": items, "notes": ""}


def draft_from_model(text: str, products: list[Product]) -> Optional[dict[str, Any]]:
    """Pide a la IA un borrador. Si no responde bien, se usa la lectura directa."""
    from app.infrastructure.ai.ai_text_provider import chat_completion

    catalog = [
        {
            "nombre": product.name,
            "precio": product.price_cop,
            "detalle": (getattr(product, "details", "") or "")[:180],
        }
        for product in products
        if product.price_cop
    ]
    prompt = (
        "Lee la nota del negocio y arma la cotización.\n"
        "El nombre de cada línea es solo el producto o servicio, como sale en un documento formal. "
        "No copies la frase. No pongas en el nombre 'le vendí', 'vendí', la cantidad ni el precio.\n"
        "Si la nota nombra un producto del inventario, aunque sea por una parte del nombre o por su código, "
        "usa el nombre exacto y el precio de ese producto. Un número que forma parte del nombre, como Kit 4500, no es el precio. "
        "Si dos productos del inventario encajan, no elijas uno.\n"
        "Ejemplo: si la nota dice 'le vendi cortes 5 por 20.000 y un gel a 10.000', las líneas son "
        '{"name":"Cortes","qty":5,"unit_price_cop":20000} y {"name":"Gel","qty":1,"unit_price_cop":10000}.\n'
        "La cantidad va en qty. El precio es unitario, en pesos, y solo si la nota o el inventario lo dicen. "
        "Si la nota dice otro precio, usa el de la nota. "
        "No inventes precios, productos ni un cliente que la nota no nombre.\n"
        "Corrige solo la ortografía evidente del producto. Responde solo JSON con "
        '{"client_name":"","items":[{"name":"","qty":1,"unit_price_cop":0}],"notes":""}.\n'
        f"Inventario: {json.dumps(catalog, ensure_ascii=False)}\n"
        f"Pedido: {text}"
    )
    try:
        raw = chat_completion(
            [{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=500,
            timeout=20,
        )
    except Exception:
        return None
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        return None
    allowed = {_digits(match.group(1)) for match in _PRICE.finditer(text)}
    allowed.update(int(product.price_cop) for product in products if product.price_cop)
    cleaned = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = clean_line_name(str(item.get("name") or ""))
        try:
            qty = int(item.get("qty") or 1)
            price = int(item.get("unit_price_cop") or 0)
        except (TypeError, ValueError):
            continue
        if name and price in allowed and qty > 0:
            cleaned.append({"name": name[:120], "qty": qty, "unit_price_cop": price, "detail": ""})
    if not cleaned:
        return None
    client = str(data.get("client_name") or "").strip()[:255]
    if client and client.lower() not in text.lower():
        client = ""
    return {
        "client_name": client,
        "items": cleaned,
        "notes": "",
    }


def _merge_draft(text: str, parsed: dict[str, Any], modeled: dict[str, Any]) -> dict[str, Any]:
    unused = list(modeled.get("items") or [])
    items = []
    for item in parsed["items"]:
        name = item["name"]
        for index, candidate in enumerate(unused):
            proposed = str(candidate.get("name") or "")
            if candidate.get("unit_price_cop") == item["unit_price_cop"] and _name_fits(
                f"{text} {item['name']}", proposed
            ):
                name = proposed
                unused.pop(index)
                break
        items.append({**item, "name": name[:120]})
    client = parsed.get("client_name") or ""
    proposed_client = str(modeled.get("client_name") or "").strip()
    if not client and proposed_client and proposed_client.lower() in text.lower():
        client = proposed_client[:255]
    return {"client_name": client, "items": items, "notes": ""}


def _product_for_price(name: str, price: int, products: list[Product]) -> Optional[Product]:
    """Si la IA acortó el nombre, lo vuelve a unir con el producto del mismo precio."""
    spoken = {word for word in _key(name).split() if word not in _MATCH_STOP and not word.isdigit()}
    if not spoken or price <= 0:
        return None
    hits = []
    for product in products:
        tokens = set(_key(product.name or "").split())
        catalog_price = int(product.price_cop or 0)
        if spoken <= tokens and (catalog_price == price or price in _name_numbers(product)):
            hits.append(product)
    return hits[0] if len(hits) == 1 else None


def apply_catalog(items: list[Any], products: list[Product], text: str = "") -> list[dict[str, Any]]:
    """Pone el nombre del inventario y, si el precio era el código del producto, el precio real."""
    applied = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        try:
            qty = int(item.get("qty") or 1)
            price = int(item.get("unit_price_cop") or 0)
        except (TypeError, ValueError):
            continue
        product = _product_match(name, products) or _product_for_price(name, price, products)
        if product:
            name = (product.name or name).strip()
            catalog_price = int(product.price_cop or 0)
            stated = bool(text) and _explicit_amount(text, price)
            if catalog_price and (price <= 0 or (price in _name_numbers(product) and price != catalog_price and not stated)):
                price = catalog_price
        if name and qty > 0:
            applied.append({
                "name": name[:120],
                "qty": qty,
                "unit_price_cop": price,
                "detail": str(item.get("detail") or "")[:160],
            })
    return applied


def _explicit_amount(text: str, amount: int) -> bool:
    if amount <= 0:
        return False
    dotted = f"{amount:,}".replace(",", ".")
    patterns = (
        rf"(?:a|por|vale|precio|\$)\s*\$?\s*{re.escape(dotted)}\b",
        rf"(?:a|por|vale|precio|\$)\s*\$?\s*{amount}\b",
        rf"\b{re.escape(dotted)}\b",
    )
    return any(re.search(pattern, text or "", re.IGNORECASE) for pattern in patterns)


def draft_quote(text: str, products: list[Product]) -> dict[str, Any]:
    parsed = None
    error: Optional[ValueError] = None
    try:
        parsed = parse_quote_request(text, products)
    except ValueError as exc:
        error = exc
    modeled = draft_from_model(text, products)
    draft = None
    if parsed and modeled:
        draft = _merge_draft(text, parsed, modeled)
    elif parsed:
        draft = parsed
    elif modeled:
        draft = modeled
    if draft:
        draft["items"] = apply_catalog(draft.get("items") or [], products, text)
        if draft["items"]:
            return draft
    if error:
        raise error
    raise ValueError("No encontré un precio. Escríbelo, o cárgalo antes en Inventario.")
