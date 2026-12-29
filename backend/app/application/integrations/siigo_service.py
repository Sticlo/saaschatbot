"""Siigo Nube: la factura electrónica de un pedido que el negocio ya cobró."""

from __future__ import annotations

import base64
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from app.application.billing.plan_service import SIIGO_PLAN_MESSAGE, siigo_allowed
from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
from app.application.orders.order_service import STATUS_DISPATCHED, STATUS_READY, get_order
from app.domain.entities import Order, SiigoInvoice, Tenant
from app.shared.core import secret_box

log = logging.getLogger(__name__)

API = "https://api.siigo.com"
PARTNER_ID = "Omitel"
HTTP_TIMEOUT = 25.0
BOGOTA = ZoneInfo("America/Bogota")
MAX_PRODUCT_PAGES = 4
PRODUCT_PAGE = 100

# city_code -> (state_code, nombre). Códigos DANE que pide Siigo al crear el cliente.
CITIES = {
    "11001": ("11", "Bogotá"),
    "05001": ("05", "Medellín"),
    "76001": ("76", "Cali"),
    "08001": ("08", "Barranquilla"),
    "13001": ("13", "Cartagena"),
    "68001": ("68", "Bucaramanga"),
    "66001": ("66", "Pereira"),
    "17001": ("17", "Manizales"),
    "47001": ("47", "Santa Marta"),
    "54001": ("54", "Cúcuta"),
    "73001": ("73", "Ibagué"),
    "50001": ("50", "Villavicencio"),
    "52001": ("52", "Pasto"),
    "23001": ("23", "Montería"),
    "41001": ("41", "Neiva"),
    "63001": ("63", "Armenia"),
    "19001": ("19", "Popayán"),
    "70001": ("70", "Sincelejo"),
    "20001": ("20", "Valledupar"),
    "15001": ("15", "Tunja"),
}

_NAME_RE = re.compile(r"[^A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9 ]+")
_DIGITS = re.compile(r"\d+")


class SiigoError(ValueError):
    pass


def _http(method: str, url: str, *, headers: dict, json: Optional[dict] = None, params: Optional[dict] = None):
    try:
        return httpx.request(method, url, headers=headers, json=json, params=params, timeout=HTTP_TIMEOUT)
    except httpx.HTTPError as exc:
        log.warning("Siigo no respondió: %s", exc.__class__.__name__)
        raise SiigoError("Siigo no respondió. Intenta de nuevo en un momento.") from exc


def _error_text(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        errors = payload.get("Errors") or payload.get("errors") or []
        if isinstance(errors, list) and errors:
            first = errors[0] if isinstance(errors[0], dict) else {}
            message = str(first.get("Message") or first.get("message") or "").strip()
            if message:
                return message[:240]
        detail = str(payload.get("message") or payload.get("detail") or "").strip()
        if detail:
            return detail[:240]
    return fallback


def _rows(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("results", "Results", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    return []


def _clean_name(raw: str, fallback: str = "Cliente") -> str:
    text = " ".join(_NAME_RE.sub(" ", raw or "").split())
    return (text or fallback)[:100]


def _order_amount(order: Order) -> int:
    digits = "".join(_DIGITS.findall(order.total or ""))
    if digits and len(digits) <= 9:
        return int(digits)
    return 0


def _require_allowed(db: Session, tenant: Tenant) -> None:
    if not siigo_allowed(db, tenant):
        raise SiigoError(SIIGO_PLAN_MESSAGE)


def _profile_conn(db: Session, tenant_id: uuid.UUID) -> tuple[Any, dict]:
    profile = get_or_create_tenant_profile(db, tenant_id)
    conn = profile.siigo_connection if isinstance(profile.siigo_connection, dict) else {}
    return profile, conn


def _connected(conn: dict) -> bool:
    return bool(conn.get("username") and conn.get("access_key"))


def public_view(connection: Optional[dict], *, allowed: bool, invoices: Optional[list[dict]] = None) -> dict:
    conn = connection if isinstance(connection, dict) else {}
    connected = _connected(conn)
    defaults = conn.get("defaults") if isinstance(conn.get("defaults"), dict) else {}
    return {
        "allowed": allowed,
        "connected": connected,
        "username": conn.get("username") or "",
        "status": conn.get("status") or "",
        "last_error": conn.get("last_error") or "",
        "synced_at": conn.get("synced_at") or "",
        "plan_message": "" if allowed else SIIGO_PLAN_MESSAGE,
        "document_types": conn.get("document_types") or [],
        "sellers": conn.get("sellers") or [],
        "payment_types": conn.get("payment_types") or [],
        "taxes": conn.get("taxes") or [],
        "products": conn.get("products") or [],
        "defaults": {
            "document_id": defaults.get("document_id"),
            "seller_id": defaults.get("seller_id"),
            "payment_id": defaults.get("payment_id"),
            "tax_id": defaults.get("tax_id"),
            "product_code": defaults.get("product_code") or "",
        },
        "cities": [{"code": code, "name": name} for code, (_, name) in CITIES.items()],
        "invoices": invoices or [],
    }


def invoice_to_dict(row: SiigoInvoice) -> dict:
    return {
        "id": str(row.id),
        "order_id": str(row.order_id) if row.order_id else None,
        "siigo_id": row.siigo_id,
        "number": row.number,
        "stamp_status": row.stamp_status,
        "stamp_label": _stamp_label(row.stamp_status),
        "cufe": row.cufe,
        "stamp_error": row.stamp_error,
        "customer_identification": row.customer_identification,
        "total_cop": row.total_cop,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _stamp_label(status: str) -> str:
    key = (status or "").strip().lower()
    if key == "accepted":
        return "Aceptada por la DIAN"
    if key == "rejected":
        return "Rechazada por la DIAN"
    if key in {"draft", "sending", ""}:
        return "Creada en Siigo, pendiente de la DIAN"
    return status or "En Siigo"


def list_invoices(db: Session, tenant_id: uuid.UUID) -> list[dict]:
    rows = (
        db.query(SiigoInvoice)
        .filter(SiigoInvoice.tenant_id == tenant_id)
        .order_by(SiigoInvoice.created_at.desc())
        .limit(300)
        .all()
    )
    return [invoice_to_dict(row) for row in rows]


def get_invoice(db: Session, tenant_id: uuid.UUID, invoice_id: uuid.UUID) -> SiigoInvoice:
    row = (
        db.query(SiigoInvoice)
        .filter(SiigoInvoice.id == invoice_id, SiigoInvoice.tenant_id == tenant_id)
        .first()
    )
    if row is None:
        raise LookupError("Factura no encontrada")
    return row


def connection_view(db: Session, tenant: Tenant) -> dict:
    profile, conn = _profile_conn(db, tenant.id)
    return public_view(conn, allowed=siigo_allowed(db, tenant), invoices=list_invoices(db, tenant.id))


def _auth_headers() -> dict:
    return {"Content-Type": "application/json", "Partner-Id": PARTNER_ID}


def _login(username: str, access_key: str) -> tuple[str, datetime]:
    response = _http(
        "POST",
        f"{API}/auth",
        headers=_auth_headers(),
        json={"username": username, "access_key": access_key},
    )
    payload = {}
    try:
        payload = response.json()
    except Exception:
        payload = {}
    if response.status_code in {401, 403}:
        raise SiigoError("Siigo rechazó el usuario o la llave. En Siigo Nube: Alianzas → Mi Credencial API.")
    if response.status_code >= 400:
        raise SiigoError(_error_text(payload, "Siigo no pudo iniciar sesión."))
    token = str(payload.get("access_token") or "").strip()
    if not token:
        raise SiigoError("Siigo no devolvió el permiso de acceso.")
    expires = int(payload.get("expires_in") or 86400)
    until = datetime.now(timezone.utc) + timedelta(seconds=max(60, expires - 120))
    return token, until


def _token(db: Session, profile, conn: dict, *, force: bool = False) -> str:
    token = secret_box.decrypt(conn.get("token") or "")
    expires_raw = conn.get("token_expires_at") or ""
    fresh = False
    if token and expires_raw and not force:
        try:
            expires = datetime.fromisoformat(expires_raw)
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            fresh = expires > datetime.now(timezone.utc)
        except ValueError:
            fresh = False
    if fresh:
        return token
    username = str(conn.get("username") or "")
    access_key = secret_box.decrypt(conn.get("access_key") or "")
    if not username or not access_key:
        raise SiigoError("Primero conecta Siigo.")
    token, until = _login(username, access_key)
    conn["token"] = secret_box.encrypt(token)
    conn["token_expires_at"] = until.isoformat()
    profile.siigo_connection = dict(conn)
    db.flush()
    return token


def _call(db: Session, profile, conn: dict, method: str, path: str, *, json: Optional[dict] = None, params: Optional[dict] = None) -> Any:
    token = _token(db, profile, conn)
    headers = {
        "Authorization": f"Bearer {token}",
        "Partner-Id": PARTNER_ID,
        "Content-Type": "application/json",
    }
    response = _http(method, f"{API}{path}", headers=headers, json=json, params=params)
    if response.status_code == 401:
        token = _token(db, profile, conn, force=True)
        headers["Authorization"] = f"Bearer {token}"
        response = _http(method, f"{API}{path}", headers=headers, json=json, params=params)
    payload: Any = {}
    if response.content:
        try:
            payload = response.json()
        except Exception:
            payload = {}
    if response.status_code in {401, 403}:
        raise SiigoError("Siigo rechazó la conexión. Vuelve a pegar el usuario y la llave.")
    if response.status_code >= 400:
        raise SiigoError(_error_text(payload, "Siigo no pudo completar la operación."))
    return payload


def _pick(rows: list[dict], key: str = "id") -> Optional[Any]:
    if len(rows) == 1:
        return rows[0].get(key)
    return None


def _load_catalogs(db: Session, profile, conn: dict) -> dict:
    documents = []
    for row in _rows(_call(db, profile, conn, "GET", "/v1/document-types", params={"type": "FV"})):
        doc_id = row.get("id")
        if doc_id is None:
            continue
        documents.append({
            "id": int(doc_id),
            "name": str(row.get("name") or row.get("code") or doc_id)[:80],
            "electronic": bool(row.get("electronic") or row.get("automatic_number")),
        })
    sellers = []
    for row in _rows(_call(db, profile, conn, "GET", "/v1/users")):
        if row.get("id") is None:
            continue
        name = " ".join(str(row.get(part) or "") for part in ("first_name", "last_name")).strip()
        sellers.append({"id": int(row["id"]), "name": (name or str(row.get("username") or row["id"]))[:80]})
    payments = []
    for row in _rows(_call(db, profile, conn, "GET", "/v1/payment-types", params={"document_type": "FV"})):
        if row.get("id") is None:
            continue
        payments.append({
            "id": int(row["id"]),
            "name": str(row.get("name") or row["id"])[:80],
            "due_date": bool(row.get("due_date")),
        })
    taxes = []
    for row in _rows(_call(db, profile, conn, "GET", "/v1/taxes")):
        if row.get("id") is None:
            continue
        kind = str(row.get("type") or "")
        if kind and kind.upper() not in {"IVA", "IMPOCONSUMO", ""}:
            continue
        taxes.append({
            "id": int(row["id"]),
            "name": str(row.get("name") or row["id"])[:80],
            "percentage": float(row.get("percentage") or 0),
        })
    products = []
    for page in range(1, MAX_PRODUCT_PAGES + 1):
        payload = _call(db, profile, conn, "GET", "/v1/products", params={"page": page, "page_size": PRODUCT_PAGE})
        batch = _rows(payload)
        for row in batch:
            code = str(row.get("code") or "").strip()
            if not code or row.get("active") is False:
                continue
            products.append({"code": code[:80], "name": str(row.get("name") or code)[:120]})
        pagination = payload.get("pagination") if isinstance(payload, dict) else {}
        total = int((pagination or {}).get("total_results") or 0)
        if not batch or (total and len(products) >= total) or len(batch) < PRODUCT_PAGE:
            break
    previous = conn.get("defaults") if isinstance(conn.get("defaults"), dict) else {}
    defaults = {
        "document_id": previous.get("document_id") or _pick(documents),
        "seller_id": previous.get("seller_id") or _pick(sellers),
        "payment_id": previous.get("payment_id") or _pick(payments),
        "tax_id": previous.get("tax_id") if previous.get("tax_id") is not None else _pick(taxes),
        "product_code": previous.get("product_code") or (_pick(products, "code") or ""),
    }
    if defaults["document_id"] is not None and not any(row["id"] == defaults["document_id"] for row in documents):
        defaults["document_id"] = _pick(documents)
    if defaults["seller_id"] is not None and not any(row["id"] == defaults["seller_id"] for row in sellers):
        defaults["seller_id"] = _pick(sellers)
    if defaults["payment_id"] is not None and not any(row["id"] == defaults["payment_id"] for row in payments):
        defaults["payment_id"] = _pick(payments)
    if defaults["tax_id"] is not None and not any(row["id"] == defaults["tax_id"] for row in taxes):
        defaults["tax_id"] = _pick(taxes)
    if defaults["product_code"] and not any(row["code"] == defaults["product_code"] for row in products):
        defaults["product_code"] = _pick(products, "code") or ""
    conn = dict(conn)
    conn.update({
        "document_types": documents,
        "sellers": sellers,
        "payment_types": payments,
        "taxes": taxes,
        "products": products,
        "defaults": defaults,
        "status": "ok",
        "last_error": "",
        "synced_at": datetime.now(timezone.utc).isoformat(),
    })
    return conn


def connect(db: Session, tenant: Tenant, username_raw: str, access_key_raw: str) -> dict:
    _require_allowed(db, tenant)
    username = (username_raw or "").strip()
    access_key = (access_key_raw or "").strip()
    if not username or "@" not in username:
        raise SiigoError("Escribe el usuario de Siigo. Suele ser el correo con el que entras.")
    if len(access_key) < 8:
        raise SiigoError("Pega la llave de la API de Siigo.")
    token, until = _login(username, access_key)
    profile, _ = _profile_conn(db, tenant.id)
    conn = {
        "username": username[:180],
        "access_key": secret_box.encrypt(access_key),
        "token": secret_box.encrypt(token),
        "token_expires_at": until.isoformat(),
        "status": "ok",
        "last_error": "",
    }
    try:
        conn = _load_catalogs(db, profile, conn)
    except SiigoError as exc:
        conn["status"] = "error"
        conn["last_error"] = str(exc)
        profile.siigo_connection = conn
        db.flush()
        raise
    profile.siigo_connection = conn
    db.flush()
    return public_view(conn, allowed=True, invoices=list_invoices(db, tenant.id))


def refresh(db: Session, tenant: Tenant) -> dict:
    _require_allowed(db, tenant)
    profile, conn = _profile_conn(db, tenant.id)
    if not _connected(conn):
        raise SiigoError("Primero conecta Siigo.")
    try:
        conn = _load_catalogs(db, profile, dict(conn))
    except SiigoError as exc:
        conn = dict(conn)
        conn["status"] = "error"
        conn["last_error"] = str(exc)
        profile.siigo_connection = conn
        db.flush()
        raise
    profile.siigo_connection = conn
    db.flush()
    return public_view(conn, allowed=True, invoices=list_invoices(db, tenant.id))


def save_defaults(db: Session, tenant: Tenant, payload: dict) -> dict:
    _require_allowed(db, tenant)
    profile, conn = _profile_conn(db, tenant.id)
    if not _connected(conn):
        raise SiigoError("Primero conecta Siigo.")
    conn = dict(conn)
    defaults = dict(conn.get("defaults") or {})
    documents = {row["id"] for row in conn.get("document_types") or []}
    sellers = {row["id"] for row in conn.get("sellers") or []}
    payments = {row["id"] for row in conn.get("payment_types") or []}
    taxes = {row["id"] for row in conn.get("taxes") or []}
    products = {row["code"] for row in conn.get("products") or []}
    if payload.get("document_id") is not None:
        if int(payload["document_id"]) not in documents:
            raise SiigoError("Ese comprobante no está en tu Siigo.")
        defaults["document_id"] = int(payload["document_id"])
    if payload.get("seller_id") is not None:
        if int(payload["seller_id"]) not in sellers:
            raise SiigoError("Ese vendedor no está en tu Siigo.")
        defaults["seller_id"] = int(payload["seller_id"])
    if payload.get("payment_id") is not None:
        if int(payload["payment_id"]) not in payments:
            raise SiigoError("Ese medio de pago no está en tu Siigo.")
        defaults["payment_id"] = int(payload["payment_id"])
    if "tax_id" in payload:
        tax_id = payload.get("tax_id")
        if tax_id in (None, "", 0, "0"):
            defaults["tax_id"] = None
        elif int(tax_id) not in taxes:
            raise SiigoError("Ese impuesto no está en tu Siigo.")
        else:
            defaults["tax_id"] = int(tax_id)
    if payload.get("product_code") is not None:
        code = str(payload.get("product_code") or "").strip()
        if code and code not in products:
            raise SiigoError("Ese producto no está en tu Siigo.")
        defaults["product_code"] = code
    conn["defaults"] = defaults
    profile.siigo_connection = conn
    db.flush()
    return public_view(conn, allowed=True, invoices=list_invoices(db, tenant.id))


def disconnect(db: Session, tenant_id: uuid.UUID) -> None:
    profile, _ = _profile_conn(db, tenant_id)
    profile.siigo_connection = None
    db.flush()


def _customer_exists(db: Session, profile, conn: dict, identification: str) -> bool:
    payload = _call(db, profile, conn, "GET", "/v1/customers", params={"identification": identification})
    for row in _rows(payload):
        if str(row.get("identification") or "") == identification:
            return True
    return False


def _customer_payload(data: dict) -> dict:
    identification = "".join(_DIGITS.findall(data.get("identification") or ""))
    if len(identification) < 5:
        raise SiigoError("Escribe la cédula o el NIT del cliente.")
    id_type = "31" if str(data.get("id_type") or "") == "31" else "13"
    city_code = str(data.get("city_code") or "")
    if city_code not in CITIES:
        raise SiigoError("Elige la ciudad del cliente.")
    address = " ".join((data.get("address") or "").split())
    if len(address) < 5:
        raise SiigoError("Escribe la dirección del cliente.")
    state_code, _ = CITIES[city_code]
    phone = "".join(_DIGITS.findall(data.get("phone") or ""))[-10:]
    if id_type == "31":
        name: Any = _clean_name(data.get("name") or "", "Empresa")
        person_type = "Company"
        first, last = name, ""
    else:
        first = _clean_name(data.get("name") or "", "Cliente")
        last = _clean_name(data.get("last_name") or "", first)
        name = [first, last]
        person_type = "Person"
    customer = {
        "person_type": person_type,
        "id_type": id_type,
        "identification": identification,
        "branch_office": 0,
        "name": name,
        "address": {
            "address": address[:256],
            "city": {"country_code": "Co", "state_code": state_code, "city_code": city_code},
        },
        "contacts": [{"first_name": first[:50], "last_name": last[:50]}],
    }
    if phone:
        customer["phones"] = [{"number": phone}]
    return customer


def issue_invoice(db: Session, tenant: Tenant, order_id: uuid.UUID, data: dict) -> SiigoInvoice:
    """Solo una persona del panel emite. Ni la IA ni el comprobante llaman esto solos."""
    existing = (
        db.query(SiigoInvoice)
        .filter(SiigoInvoice.tenant_id == tenant.id, SiigoInvoice.order_id == order_id)
        .first()
    )
    if existing is not None:
        return existing
    _require_allowed(db, tenant)
    if not data.get("authorized"):
        raise SiigoError("La factura electrónica la emite una persona. Déjala lista y revísala antes.")
    if not data.get("payment_confirmed"):
        raise SiigoError("Confirma que el pago sí te llegó antes de emitir la factura.")
    order = get_order(db, tenant.id, order_id)
    if order.status not in (STATUS_READY, STATUS_DISPATCHED):
        raise SiigoError("La factura sale cuando el pedido ya está pagado.")
    profile, conn = _profile_conn(db, tenant.id)
    if not _connected(conn):
        raise SiigoError("Primero conecta Siigo.")
    defaults = conn.get("defaults") if isinstance(conn.get("defaults"), dict) else {}
    document_id = data.get("document_id") or defaults.get("document_id")
    seller_id = data.get("seller_id") or defaults.get("seller_id")
    payment_id = data.get("payment_id") or defaults.get("payment_id")
    product_code = str(data.get("product_code") or defaults.get("product_code") or "").strip()
    tax_id = data["tax_id"] if data.get("tax_id") not in (None, "", 0) else defaults.get("tax_id")
    if not document_id or not seller_id or not payment_id or not product_code:
        raise SiigoError("En Pedidos → Siigo elige el comprobante, el vendedor, el medio de pago y el producto.")
    amount = int(data.get("amount_cop") or 0) or _order_amount(order)
    if amount <= 0:
        raise SiigoError("Escribe el valor que te pagaron.")
    identification = "".join(_DIGITS.findall(data.get("identification") or ""))
    if _customer_exists(db, profile, conn, identification):
        customer: dict[str, Any] = {"identification": identification, "branch_office": 0}
    else:
        customer = _customer_payload(data)
        identification = customer["identification"]
    today = datetime.now(BOGOTA).date().isoformat()
    item: dict[str, Any] = {
        "code": product_code,
        "description": (order.items or "Pedido")[:200],
        "quantity": 1,
    }
    if tax_id:
        item["taxed_price"] = amount
        item["taxes"] = [{"id": int(tax_id)}]
    else:
        item["price"] = amount
    payment: dict[str, Any] = {"id": int(payment_id), "value": amount}
    pay_row = next((row for row in conn.get("payment_types") or [] if row.get("id") == int(payment_id)), None)
    if pay_row and pay_row.get("due_date"):
        payment["due_date"] = today
    body = {
        "document": {"id": int(document_id)},
        "date": today,
        "customer": customer,
        "seller": int(seller_id),
        "observations": f"Pedido Omitel. {(order.items or '')[:400]}".strip()[:4000],
        "items": [item],
        "payments": [payment],
        "stamp": {"send": True},
        "mail": {"send": False},
    }
    created = _call(db, profile, conn, "POST", "/v1/invoices", json=body)
    siigo_id = str(created.get("id") or "").strip()
    if not siigo_id:
        raise SiigoError("Siigo no devolvió la factura.")
    stamp = created.get("stamp") if isinstance(created.get("stamp"), dict) else {}
    if not stamp.get("status"):
        try:
            created = _call(db, profile, conn, "GET", f"/v1/invoices/{siigo_id}")
            stamp = created.get("stamp") if isinstance(created.get("stamp"), dict) else stamp
        except SiigoError:
            pass
    row = SiigoInvoice(
        tenant_id=tenant.id,
        order_id=order.id,
        siigo_id=siigo_id[:64],
        number=str(created.get("name") or created.get("number") or "")[:40],
        stamp_status=str(stamp.get("status") or "")[:24],
        cufe=str(stamp.get("cufe") or "")[:120],
        stamp_error=str(stamp.get("errors") or stamp.get("observations") or "")[:500],
        customer_identification=identification[:32],
        total_cop=int(created.get("total") or amount),
    )
    db.add(row)
    order.invoice_requested = True
    order.invoice_done = True
    if identification:
        order.invoice_number = identification[:32]
    name = " ".join(part for part in (str(data.get("name") or "").strip(), str(data.get("last_name") or "").strip()) if part)
    if name:
        order.invoice_name = name[:160]
    db.flush()
    return row


def refresh_invoice(db: Session, tenant: Tenant, invoice_id: uuid.UUID) -> SiigoInvoice:
    _require_allowed(db, tenant)
    row = get_invoice(db, tenant.id, invoice_id)
    profile, conn = _profile_conn(db, tenant.id)
    if not _connected(conn):
        raise SiigoError("Primero conecta Siigo.")
    payload = _call(db, profile, conn, "GET", f"/v1/invoices/{row.siigo_id}")
    stamp = payload.get("stamp") if isinstance(payload.get("stamp"), dict) else {}
    row.number = str(payload.get("name") or payload.get("number") or row.number)[:40]
    row.stamp_status = str(stamp.get("status") or row.stamp_status)[:24]
    row.cufe = str(stamp.get("cufe") or row.cufe)[:120]
    row.stamp_error = str(stamp.get("errors") or stamp.get("observations") or "")[:500]
    if payload.get("total"):
        row.total_cop = int(payload["total"])
    db.flush()
    return row


def invoice_pdf(db: Session, tenant: Tenant, invoice_id: uuid.UUID) -> tuple[bytes, str]:
    _require_allowed(db, tenant)
    row = get_invoice(db, tenant.id, invoice_id)
    profile, conn = _profile_conn(db, tenant.id)
    if not _connected(conn):
        raise SiigoError("Primero conecta Siigo.")
    payload = _call(db, profile, conn, "GET", f"/v1/invoices/{row.siigo_id}/pdf")
    raw_b64 = str(payload.get("base64") or "")
    if not raw_b64:
        raise SiigoError("Siigo no devolvió el PDF de la factura.")
    try:
        raw = base64.b64decode(raw_b64)
    except Exception as exc:
        raise SiigoError("Siigo devolvió un PDF que no se pudo leer.") from exc
    if not raw.startswith(b"%PDF"):
        raise SiigoError("Siigo no devolvió el PDF de la factura.")
    filename = f"{row.number or 'factura-siigo'}.pdf".replace("/", "-")
    return raw, filename
