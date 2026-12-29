"""Shopify: la tienda del negocio, su catálogo y el stock que la IA consulta antes de vender."""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from app.application.billing.plan_service import SHOPIFY_PLAN_MESSAGE, shopify_allowed
from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
from app.application.products.product_service import MAX_PRODUCTS
from app.domain.entities import Product, Tenant
from app.infrastructure.persistence.database import SessionLocal
from app.shared.core import secret_box

log = logging.getLogger(__name__)

API_VERSION = "2024-10"
HTTP_TIMEOUT = 20.0
PAGE_SIZE = 50
MAX_PAGES = 40
_SHOP_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\.myshopify\.com$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{20,200}$")

SHOP_QUERY = "{ shop { name currencyCode myshopifyDomain } }"
PRODUCTS_QUERY = """
query Products($cursor: String) {
  products(first: 50, after: $cursor, query: "status:active") {
    pageInfo { hasNextPage endCursor }
    nodes {
      title
      variants(first: 50) {
        nodes { id title price inventoryQuantity }
      }
    }
  }
}
"""
SEARCH_QUERY = """
query Search($query: String!) {
  products(first: 8, query: $query) {
    nodes {
      title
      status
      variants(first: 20) {
        nodes { id title price inventoryQuantity }
      }
    }
  }
}
"""

UNAVAILABLE = (
    "No pude consultar Shopify ahora. No confirmes precio ni stock: dile al cliente que lo confirmas en un momento."
)


class ShopifyError(ValueError):
    pass


def normalize_shop(raw: str) -> str:
    shop = (raw or "").strip().lower()
    shop = shop.removeprefix("https://").removeprefix("http://").split("/")[0]
    if shop and "." not in shop:
        shop = f"{shop}.myshopify.com"
    if not _SHOP_RE.match(shop):
        raise ShopifyError("Escribe el dominio de tu tienda, por ejemplo mitienda.myshopify.com.")
    return shop


def _clean_token(raw: str) -> str:
    token = (raw or "").strip()
    if not _TOKEN_RE.match(token):
        raise ShopifyError("Pega el token de la app de Shopify. Empieza por shpat_.")
    return token


def _graphql(shop: str, token: str, query: str, variables: Optional[dict] = None) -> dict:
    url = f"https://{shop}/admin/api/{API_VERSION}/graphql.json"
    try:
        response = httpx.post(
            url,
            headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"},
            json={"query": query, "variables": variables or {}},
            timeout=HTTP_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        log.warning("Shopify no respondió shop=%s: %s", shop, exc.__class__.__name__)
        raise ShopifyError("Shopify no respondió. Intenta de nuevo en un momento.") from exc
    if response.status_code in {401, 403}:
        raise ShopifyError("Shopify rechazó el token. Revisa que la app tenga permiso de productos e inventario.")
    if response.status_code >= 400:
        raise ShopifyError("Shopify no pudo completar la consulta.")
    payload = response.json()
    if payload.get("errors"):
        raise ShopifyError("Shopify rechazó la consulta. Revisa los permisos de la app.")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ShopifyError("Shopify devolvió una respuesta vacía.")
    return data


def _price_cop(price: Any, currency: str) -> Optional[int]:
    if (currency or "").upper() != "COP":
        return None
    try:
        value = int(round(float(price)))
    except (TypeError, ValueError):
        return None
    if 0 <= value <= 1_000_000_000:
        return value
    return None


def _stock(quantity: Any) -> Optional[int]:
    if quantity is None:
        return None
    try:
        return max(0, min(1_000_000, int(quantity)))
    except (TypeError, ValueError):
        return None


def _variant_name(product_title: str, variant_title: str) -> str:
    title = " ".join((product_title or "").split())
    variant = " ".join((variant_title or "").split())
    if not variant or variant.lower() == "default title":
        name = title
    else:
        name = f"{title} - {variant}"
    return name[:120]


def _variants(shop_data: dict, currency: str) -> list[dict]:
    rows = []
    for product in shop_data.get("nodes") or []:
        if (product.get("status") or "ACTIVE").upper() not in {"ACTIVE", ""}:
            continue
        for variant in (product.get("variants") or {}).get("nodes") or []:
            external_id = str(variant.get("id") or "")[:80]
            name = _variant_name(product.get("title") or "", variant.get("title") or "")
            if not external_id or not name:
                continue
            price = variant.get("price")
            rows.append({
                "external_id": external_id,
                "name": name,
                "price_cop": _price_cop(price, currency),
                "stock": _stock(variant.get("inventoryQuantity")),
                "details": "" if (currency or "").upper() == "COP" else f"Precio en Shopify: {price} {currency}".strip(),
            })
    return rows


def _fetch_catalog(shop: str, token: str, currency: str) -> list[dict]:
    rows: list[dict] = []
    cursor = None
    for _ in range(MAX_PAGES):
        data = _graphql(shop, token, PRODUCTS_QUERY, {"cursor": cursor})
        block = data.get("products") or {}
        rows.extend(_variants(block, currency))
        page = block.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            break
        cursor = page.get("endCursor")
        if not cursor:
            break
    return rows[:MAX_PRODUCTS]


def _apply_catalog(db: Session, tenant_id: uuid.UUID, rows: list[dict]) -> int:
    existing = {
        product.external_id: product
        for product in db.query(Product).filter(Product.tenant_id == tenant_id, Product.external_id.isnot(None)).all()
    }
    seen = set()
    count = db.query(Product).filter(Product.tenant_id == tenant_id).count()
    for row in rows:
        seen.add(row["external_id"])
        product = existing.get(row["external_id"])
        if product is None:
            if count >= MAX_PRODUCTS:
                break
            product = Product(tenant_id=tenant_id, external_id=row["external_id"], position=count, photos=[])
            db.add(product)
            count += 1
        product.name = row["name"]
        product.price_cop = row["price_cop"]
        product.stock = row["stock"]
        product.details = row["details"] or None
    for external_id, product in existing.items():
        if external_id not in seen:
            product.stock = 0
    db.flush()
    return len(seen)


def public_view(connection: Optional[dict], *, allowed: bool) -> dict:
    conn = connection if isinstance(connection, dict) else {}
    connected = bool(conn.get("shop") and conn.get("token"))
    return {
        "allowed": allowed,
        "connected": connected,
        "status": conn.get("status") or "",
        "shop": conn.get("shop") or "",
        "shop_name": conn.get("shop_name") or "",
        "currency": conn.get("currency") or "",
        "product_count": int(conn.get("product_count") or 0),
        "synced_at": conn.get("synced_at") or "",
        "last_error": conn.get("last_error") or "",
        "plan_message": "" if allowed else SHOPIFY_PLAN_MESSAGE,
    }


def _require_allowed(db: Session, tenant: Tenant) -> None:
    if not shopify_allowed(db, tenant):
        raise ShopifyError(SHOPIFY_PLAN_MESSAGE)


def connect(db: Session, tenant: Tenant, shop_raw: str, token_raw: str) -> dict:
    _require_allowed(db, tenant)
    shop = normalize_shop(shop_raw)
    token = _clean_token(token_raw)
    data = _graphql(shop, token, SHOP_QUERY)
    info = data.get("shop") or {}
    currency = str(info.get("currencyCode") or "")
    rows = _fetch_catalog(shop, token, currency)
    imported = _apply_catalog(db, tenant.id, rows)
    profile = get_or_create_tenant_profile(db, tenant.id)
    profile.shopify_connection = {
        "shop": shop,
        "token": secret_box.encrypt(token),
        "shop_name": str(info.get("name") or shop)[:120],
        "currency": currency[:8],
        "status": "ok",
        "product_count": imported,
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "last_error": "",
    }
    db.flush()
    return public_view(profile.shopify_connection, allowed=True)


def sync(db: Session, tenant: Tenant) -> dict:
    _require_allowed(db, tenant)
    profile = get_or_create_tenant_profile(db, tenant.id)
    conn = profile.shopify_connection if isinstance(profile.shopify_connection, dict) else {}
    token = secret_box.decrypt(conn.get("token") or "")
    shop = conn.get("shop") or ""
    if not shop or not token:
        raise ShopifyError("Primero conecta tu tienda de Shopify.")
    try:
        rows = _fetch_catalog(shop, token, conn.get("currency") or "")
        imported = _apply_catalog(db, tenant.id, rows)
    except ShopifyError as exc:
        conn = {**conn, "status": "error", "last_error": str(exc)}
        profile.shopify_connection = conn
        db.flush()
        raise
    profile.shopify_connection = {
        **conn,
        "status": "ok",
        "product_count": imported,
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "last_error": "",
    }
    db.flush()
    return public_view(profile.shopify_connection, allowed=True)


def disconnect(db: Session, tenant_id: uuid.UUID) -> None:
    profile = get_or_create_tenant_profile(db, tenant_id)
    profile.shopify_connection = None
    db.flush()


def shopify_ai_tools(profile: Any) -> list[dict]:
    conn = getattr(profile, "shopify_connection", None) if profile is not None else None
    if not isinstance(conn, dict) or conn.get("status") != "ok" or not conn.get("token"):
        return []
    return [
        {
            "type": "function",
            "function": {
                "name": "shopify_buscar_producto",
                "description": "Busca en la tienda Shopify del negocio el precio y el stock actuales de un producto.",
                "parameters": {
                    "type": "object",
                    "properties": {"consulta": {"type": "string", "description": "Nombre, talla o lo que pidió el cliente"}},
                    "required": ["consulta"],
                },
            },
        }
    ]


def shopify_tools_block(tools: list[dict]) -> str:
    if not any((tool.get("function") or {}).get("name") == "shopify_buscar_producto" for tool in tools):
        return ""
    return (
        "\n\nLa tienda Shopify del negocio está conectada.\n"
        "- Antes de decir un precio o que hay unidades, consulta shopify_buscar_producto con lo que pidió el cliente.\n"
        "- Responde con el precio y el stock que devuelva la consulta. Si dice agotado, dilo y ofrece lo más parecido que sí tenga.\n"
        "- Si la consulta falla, no inventes: di que lo confirmas en un momento."
    )


def _format_rows(rows: list[dict], currency: str) -> str:
    if not rows:
        return "Shopify no encontró ese producto."
    lines = []
    for row in rows[:8]:
        if row["price_cop"] is not None:
            price = f"${row['price_cop']:,}".replace(",", ".")
        elif row["details"]:
            price = row["details"]
        else:
            price = "sin precio"
        if row["stock"] is None:
            stock = "stock sin contar"
        elif row["stock"] == 0:
            stock = "agotado"
        else:
            stock = f"quedan {row['stock']}"
        lines.append(f"- {row['name']}: {price}, {stock}")
    if currency and currency != "COP":
        lines.append(f"La tienda cobra en {currency}.")
    return "\n".join(lines)


def run_shopify_tool(tenant_id: uuid.UUID, name: str, arguments: dict) -> str:
    if name != "shopify_buscar_producto":
        return "Esa consulta no está permitida."
    query = " ".join(str((arguments or {}).get("consulta") or "").split())[:80]
    if not query:
        return "Dime qué producto buscar en Shopify."
    with SessionLocal() as db:
        tenant = db.get(Tenant, tenant_id)
        if tenant is None or not shopify_allowed(db, tenant):
            return SHOPIFY_PLAN_MESSAGE
        profile = get_or_create_tenant_profile(db, tenant_id)
        conn = profile.shopify_connection if isinstance(profile.shopify_connection, dict) else {}
        token = secret_box.decrypt(conn.get("token") or "")
        shop = conn.get("shop") or ""
        currency = conn.get("currency") or ""
        if conn.get("status") != "ok" or not shop or not token:
            return UNAVAILABLE
        try:
            data = _graphql(shop, token, SEARCH_QUERY, {"query": query})
            rows = _variants(data.get("products") or {}, currency)
            for row in rows:
                product = (
                    db.query(Product)
                    .filter(Product.tenant_id == tenant_id, Product.external_id == row["external_id"])
                    .one_or_none()
                )
                if product is not None:
                    product.price_cop = row["price_cop"]
                    product.stock = row["stock"]
            db.commit()
        except ShopifyError:
            db.rollback()
            return UNAVAILABLE
        return _format_rows(rows, currency)
