"""Productos del negocio: lo que la IA ofrece, a qué precio y cuántos quedan."""
from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Optional

from fastapi import UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.application.outbound.tenant_asset_service import save_product_photo
from app.domain.entities import Product

MAX_PRODUCTS = 3000
MAX_PHOTOS = 4
_PROMPT_MAX_CHARS = 7000
# Con catálogos grandes van primero los productos que el cliente nombró en la conversación.
_RELEVANT_MAX = 60
_STOPWORDS = frozenset(
    "de la el los las un una unos unas y o a en con para por que qué cual cuál cuanto cuánto cuesta vale "
    "precio precios tiene tienen tienes hay me te se su sus mi mis es son del al lo le les quiero busco "
    "necesito como cómo hola buenas buenos dias tardes noches gracias favor si no ya más mas muy esto "
    "eso este esta estos estas".split()
)
_MAX_QTY = 999


@dataclass(frozen=True)
class StockChange:
    name: str
    sold: int
    left: int


def product_ref(product: Product) -> str:
    return product.id.hex[:8]


def list_products(db: Session, tenant_id: uuid.UUID) -> list[Product]:
    return (
        db.query(Product)
        .filter(Product.tenant_id == tenant_id)
        .order_by(Product.position.asc(), Product.created_at.asc())
        .all()
    )


def product_to_dict(product: Product) -> dict:
    return {
        "id": str(product.id),
        "name": product.name,
        "price_cop": product.price_cop,
        "stock": product.stock,
        "details": product.details or "",
        "photos": [path.rsplit("/", 1)[-1] for path in product.photos or []],
    }


def find_by_ref(products: list[Product], ref: Optional[str]) -> Optional[Product]:
    return next((p for p in products if ref and product_ref(p) == ref), None)


def add_photo(db: Session, product: Product, path: str) -> Product:
    photos = list(product.photos or [])
    if len(photos) >= MAX_PHOTOS:
        raise ValueError(f"Cada producto puede tener hasta {MAX_PHOTOS} fotos. Quita una para subir otra.")
    # Lista nueva: JSONB no detecta cambios hechos sobre la misma lista.
    product.photos = [*photos, path]
    db.flush()
    return product


def attach_uploaded_photo(db: Session, product: Product, upload: UploadFile) -> Product:
    if len(product.photos or []) >= MAX_PHOTOS:
        raise ValueError(f"Cada producto puede tener hasta {MAX_PHOTOS} fotos. Quita una para subir otra.")
    return add_photo(db, product, save_product_photo(product.tenant_id, upload))


def remove_photo(db: Session, product: Product, name: str) -> Optional[str]:
    """Quita la foto por nombre de archivo. Devuelve su ruta para borrar el archivo."""
    photos = list(product.photos or [])
    path = next((p for p in photos if p.rsplit("/", 1)[-1] == name), None)
    if path is None:
        return None
    product.photos = [p for p in photos if p != path]
    db.flush()
    return path


def photo_caption(product: Product) -> str:
    if product.price_cop is None:
        return product.name
    return f"{product.name} — {format_cop(product.price_cop)}"


def _clean_name(name: str) -> str:
    return " ".join((name or "").split())[:120]


def _clean_details(details: Optional[str]) -> Optional[str]:
    text = " ".join((details or "").split())[:500]
    return text or None


def _check_numbers(price_cop: Optional[int], stock: Optional[int]) -> None:
    if price_cop is not None and not 0 <= price_cop <= 1_000_000_000:
        raise ValueError("Revisa el precio")
    if stock is not None and not 0 <= stock <= 1_000_000:
        raise ValueError("Revisa cuántos quedan")


def create_product(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    name: str,
    price_cop: Optional[int] = None,
    stock: Optional[int] = None,
    details: Optional[str] = None,
) -> Product:
    clean = _clean_name(name)
    if not clean:
        raise ValueError("Escribe el nombre del producto")
    _check_numbers(price_cop, stock)
    count = db.query(func.count(Product.id)).filter(Product.tenant_id == tenant_id).scalar() or 0
    if count >= MAX_PRODUCTS:
        raise ValueError(f"Puedes tener hasta {MAX_PRODUCTS} productos")
    product = Product(
        tenant_id=tenant_id,
        name=clean,
        price_cop=price_cop,
        stock=stock,
        details=_clean_details(details),
        position=count,
    )
    db.add(product)
    db.flush()
    return product


def get_product(db: Session, tenant_id: uuid.UUID, product_id: uuid.UUID) -> Product:
    product = db.query(Product).filter(Product.id == product_id, Product.tenant_id == tenant_id).first()
    if product is None:
        raise LookupError("Producto no encontrado")
    return product


def update_product(db: Session, product: Product, changes: dict) -> Product:
    if "name" in changes:
        clean = _clean_name(changes["name"] or "")
        if not clean:
            raise ValueError("Escribe el nombre del producto")
        product.name = clean
    _check_numbers(changes.get("price_cop"), changes.get("stock"))
    if "price_cop" in changes:
        product.price_cop = changes["price_cop"]
    if "stock" in changes:
        product.stock = changes["stock"]
    if "details" in changes:
        product.details = _clean_details(changes["details"])
    db.flush()
    return product


def _name_key(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text or "")
    plain = "".join(c for c in plain if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"\w+", plain))


_LINE_SPLIT_RE = re.compile(r"\s+[—–-]\s+|\s*\|\s*")
_PRICE_RE = re.compile(r"\$\s*(\d{1,3}(?:[.,]\d{3})+|\d{3,})|(\d{1,3}(?:[.,]\d{3})+)")
_BULLET_RE = re.compile(r"^\s*(?:[-•*·]+|\d+[.)])\s*")


def _price_of(text: str) -> Optional[int]:
    match = _PRICE_RE.search(text)
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(1) or match.group(2))
    return int(digits) if digits else None


def parse_catalog_lines(catalog_text: str) -> list[dict]:
    """Gemini deja el catálogo como «Nombre — precio — detalles»: una línea por producto.
    Solo cuenta como producto lo que tiene precio; títulos y horarios quedan por fuera."""
    found: list[dict] = []
    for raw_line in (catalog_text or "").splitlines():
        line = _BULLET_RE.sub("", raw_line).strip()
        parts = [p.strip() for p in _LINE_SPLIT_RE.split(line) if p.strip()]
        if len(parts) < 2:
            continue
        name, rest = parts[0].rstrip(":"), parts[1:]
        price_index = next((i for i, part in enumerate(rest) if _price_of(part) is not None), None)
        if price_index is None or not name or _price_of(name) is not None:
            continue
        details = [part for i, part in enumerate(rest) if i != price_index]
        found.append(
            {"name": name, "price_cop": _price_of(rest[price_index]), "details": " · ".join(details) or None}
        )
    return found


def import_from_catalog(db: Session, tenant_id: uuid.UUID, catalog_texts: list[str]) -> int:
    """Crea los productos que se leen en los catálogos subidos. No toca los que ya existen."""
    existing = {_name_key(p.name) for p in list_products(db, tenant_id)}
    created = 0
    for text in catalog_texts:
        for item in parse_catalog_lines(text):
            key = _name_key(item["name"])
            if not key or key in existing:
                continue
            try:
                create_product(db, tenant_id=tenant_id, **item)
            except ValueError:
                return created
            existing.add(key)
            created += 1
    return created


def format_cop(amount: int) -> str:
    return "$" + f"{amount:,}".replace(",", ".")


def _availability(product: Product) -> str:
    if product.stock is None:
        return "disponible"
    if product.stock <= 0:
        return "AGOTADO"
    return f"quedan {product.stock}"


def _query_words(text: str) -> set[str]:
    words = set(_name_key(text).split())
    return {w for w in words if len(w) >= 3 and w not in _STOPWORDS}


def _word_variants(word: str) -> set[str]:
    variants = {word}
    if word.endswith("es") and len(word) > 4:
        variants.add(word[:-2])
    if word.endswith("s") and len(word) > 3:
        variants.add(word[:-1])
    return variants


def _price_hints(query: str) -> set[int]:
    """Montos del mensaje del cliente: «vale 530», «$530.000», «530 mil» → pesos COP."""
    text = query or ""
    hints: set[int] = set()
    # $1.500.000 / 530.000 / 1500000
    for match in re.finditer(r"\$?\s*(\d{1,3}(?:\.\d{3})+|\d{5,9})\b", text):
        digits = re.sub(r"\D", "", match.group(1))
        if digits:
            hints.add(int(digits))
    lower = text.lower()
    # «530», «530 mil», «cual vale 530»
    for match in re.finditer(r"\b(\d{2,4})\b", lower):
        n = int(match.group(1))
        if n < 50:
            continue
        hints.add(n)
        # En Colombia a menudo dicen «530» por $530.000
        if n < 20_000:
            hints.add(n * 1000)
        tail = lower[match.end() : match.end() + 5]
        if tail.startswith(" mil") or tail.startswith("mil"):
            hints.add(n * 1000)
    return hints


def rank_products(products: list[Product], query: str) -> list[Product]:
    """Los productos que coinciden con lo que escribió el cliente primero, el resto en su orden.
    También prioriza por precio («cuál vale 530» → la de $530.000)."""
    wanted = set().union(*(_word_variants(w) for w in _query_words(query))) if query else set()
    # No indexar dígitos sueltos como palabras de nombre (van por _price_hints).
    wanted = {w for w in wanted if not w.isdigit()}
    price_hints = _price_hints(query) if query else set()
    if not wanted and not price_hints:
        return list(products)
    scored = []
    for index, product in enumerate(products):
        name_words = set().union(*(_word_variants(w) for w in _name_key(product.name).split())) if product.name else set()
        detail_words = set(_name_key(product.details or "").split())
        score = 3 * len(wanted & name_words) + len(wanted & detail_words)
        price = product.price_cop
        if price is not None and price_hints:
            if price in price_hints:
                score += 80  # «cuál vale 530» → Fileteadora … $530.000
            elif any(h >= 10_000 and abs(price - h) <= 5_000 for h in price_hints):
                score += 25
        scored.append((score, index, product))
    hits = [p for score, _, p in sorted(scored, key=lambda s: (-s[0], s[1])) if score > 0][:_RELEVANT_MAX]
    hit_ids = {p.id for p in hits}
    return hits + [p for p in products if p.id not in hit_ids]


def _product_line(product: Product) -> str:
    if product.price_cop:
        price = format_cop(product.price_cop)
    else:
        price = "SIN PRECIO — no cotizar / no ofrecer"
    line = f"- ref={product_ref(product)} | {product.name} | {price} | {_availability(product)}"
    if product.details:
        line += f" | {product.details}"
    if product.photos:
        line += f" | 📷 {len(product.photos)} foto{'' if len(product.photos) == 1 else 's'}"
    return line


def products_prompt_block(products: list[Product], *, selling: bool, query: str = "") -> str:
    if not products:
        return ""
    ranked = rank_products(products, query)
    # Prioriza lo que sí se puede cotizar; sin precio al final (o solo si el cliente lo nombró).
    ranked = sorted(ranked, key=lambda p: (0 if p.price_cop else 1))
    lines: list[str] = []
    used = 0
    for product in ranked:
        line = _product_line(product)
        used += len(line)
        if used > _PROMPT_MAX_CHARS:
            break
        lines.append(line)
    partial = len(lines) < len(products)
    rules = [
        "- Precios: cotiza SIEMPRE con el precio de esta lista. Si el catálogo, la carta o los rangos de precios "
        "dicen otra cosa, manda esta lista (el catálogo puede estar desactualizado).",
        "- SIN PRECIO: no ofrezcas ni cotices esos productos. Si el cliente pregunta por uno sin precio, "
        "ofrece 1–2 alternativas de la lista que SÍ tengan precio (mismo uso/marca si puedes). "
        "No digas «te confirmo con el equipo».",
        "- Esta lista está al día: no necesitas confirmar con nadie si hay.",
        "- Si preguntan «cuál vale X», «la de 530», «esa de $530.000» o similar: busca en ESTA lista el "
        "producto con ese precio (o el más cercano) y nómbralo YA con marca, referencia y precio. "
        "PROHIBIDO responder solo «es el precio de partida» o «le paso el modelo» sin decir cuál es.",
        "- Ofrece y vende solo lo disponible. Si algo está AGOTADO, dilo y ofrece lo más parecido de la lista.",
        "- Si piden más unidades de las que quedan, ofrece las que hay.",
        "- El total es precio × cantidad (más el envío, si el negocio lo cobra y sabes cuánto es).",
        "- Si piden algo que no está en la lista, no lo inventes: di que lo confirmas por aquí.",
    ]
    if partial:
        rules.append(
            f"- El catálogo tiene {len(products)} productos y aquí ves {len(lines)}: los relacionados con esta "
            "conversación van primero. Si preguntan por algo que no aparece, NO digas que no lo hay: pregunta "
            "un detalle (marca, tamaño, color) o di que lo confirmas por aquí."
        )
    if any(p.photos for p in products):
        rules.append(
            "- Fotos: si piden fotos o ver un producto marcado con 📷, pon su ref en photo_ref y escribe algo breve "
            "(«¡Claro! Mira 👇»): las fotos salen aparte con el nombre y el precio. Si piden «fotos» sin decir de "
            "cuál, son del producto del que vienen hablando; si no hablaban de ninguno, pregunta de cuál. "
            "Si pide ver todas las fotos o todas las opciones SIN nombrar marca, pon photo_ref \"todas\". "
            "Si pide catálogo/fotos de UNA marca (Singer, KANSEW, JACK…), NUNCA uses \"todas\": "
            "manda solo productos de ESA marca (photo_ref de un modelo suyo con 📷, o varios de esa marca). "
            "PROHIBIDO adjuntar otra marca. Si ya las enviaste en este chat, no las repitas salvo que las pidan de nuevo."
        )
    rules.append(
        "- Si piden fotos de algo sin 📷 y ningún atajo las tiene, no prometas enviarlas: descríbelo con lo que "
        "sabes y pon en missing «fotos de <producto>»."
    )
    if selling:
        rules.append(
            '- Cuando llenes order, agrega "lines" con cada producto de la lista que lleva: '
            '[{"ref":"<ref>","qty":<cantidad>}].'
        )
    return (
        "\n\nProductos del negocio (ref | nombre | precio | disponibilidad | detalles). La ref es interna: "
        "nunca la escribas en el mensaje al cliente:\n"
        + "\n".join(lines)
        + "\n"
        + "\n".join(rules)
    )


def reserve_order_stock(db: Session, tenant_id: uuid.UUID, lines: tuple[tuple[str, int], ...]) -> list[StockChange]:
    """Descuenta lo que se vendió. Solo productos con conteo; nunca baja de 0."""
    wanted: dict[str, int] = {}
    for ref, qty in lines:
        wanted[ref] = min(wanted.get(ref, 0) + qty, _MAX_QTY)
    if not wanted:
        return []
    rows = (
        db.query(Product)
        .filter(Product.tenant_id == tenant_id, Product.stock.isnot(None))
        .with_for_update()
        .all()
    )
    changes: list[StockChange] = []
    for product in rows:
        qty = wanted.get(product_ref(product))
        if not qty:
            continue
        sold = min(qty, product.stock)
        product.stock -= sold
        changes.append(StockChange(name=product.name, sold=sold, left=product.stock))
    db.flush()
    return changes
