"""Pedidos listos para facturar, en una hoja de Google del negocio.

El dueño conecta Google una vez. Omitel crea la hoja «Facturación · Omitel» y escribe ahí
cada pedido pagado. No lee las demás hojas de la cuenta. La factura la emite una persona,
en Siigo o en el programa que use. Si Google no responde, el pedido igual queda en Omitel."""

from __future__ import annotations

import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from app.application.orders.order_service import STATUS_CANCELLED, STATUS_DISPATCHED, STATUS_READY, list_orders
from app.config import settings
from app.domain.entities import Order, Tenant, TenantProfile
from app.infrastructure.cache.redis_client import cache_delete, cache_get, cache_set
from app.shared.core.secret_box import decrypt, encrypt

log = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets"
# Solo los archivos que crea Omitel. No abre el Drive entero.
SHEETS_SCOPE = "https://www.googleapis.com/auth/drive.file"
SHEET_TITLE = "Facturación · Omitel"
TAB = "Pedidos"
HEADERS = [
    "Pedido",
    "Fecha",
    "Cliente",
    "Teléfono",
    "Documento",
    "Número",
    "Correo",
    "Productos",
    "Valor",
    "Pago",
    "Entrega",
    "Guía",
    "Estado",
    "Facturada",
]
LAST_COL = "N"
STATE_PREFIX = "gsheet_"
STATE_TTL_SECONDS = 600
TOKEN_SKEW_SECONDS = 60
SYNC_STATUSES = (STATUS_READY, STATUS_DISPATCHED, STATUS_CANCELLED)
INVOICE_PENDING_STATUSES = (STATUS_READY, STATUS_DISPATCHED)
COLUMN_WIDTHS = (280, 110, 160, 140, 100, 130, 190, 230, 110, 120, 240, 130, 190, 100)
BOGOTA = ZoneInfo("America/Bogota")

_access_cache: dict[str, tuple[str, float]] = {}


class SheetsError(Exception):
    pass


def sheets_available() -> bool:
    return bool((settings.google_client_id or "").strip() and (settings.google_client_secret or "").strip())


def sheets_status(db: Session, profile: Optional[TenantProfile], tenant_id) -> dict[str, Any]:
    connected = bool(profile and decrypt(profile.google_sheets_refresh_token or "") and profile.google_sheets_id)
    sheet_id = (profile.google_sheets_id or "") if connected and profile is not None else ""
    pending = 0
    if connected:
        pending = (
            db.query(Order)
            .filter(
                Order.tenant_id == tenant_id,
                Order.status.in_(INVOICE_PENDING_STATUSES),
                Order.invoice_done.is_(False),
            )
            .count()
        )
    synced = profile.google_sheets_synced_at if connected and profile is not None else None
    return {
        "available": sheets_available(),
        "connected": connected,
        "email": (profile.google_sheets_email or "") if connected and profile is not None else "",
        "url": f"https://docs.google.com/spreadsheets/d/{sheet_id}" if sheet_id else "",
        "pending": pending,
        "last_error": (profile.google_sheets_last_error or "") if connected and profile is not None else "",
        "synced_at": synced.isoformat() if synced else "",
    }


def start_sheets_connect(*, tenant_id, user_id) -> str:
    if not sheets_available():
        raise SheetsError("Google no está configurado en este servidor.")
    state = STATE_PREFIX + secrets.token_urlsafe(24)
    cache_set(f"gsheet_oauth:{state}", f"{tenant_id}|{user_id}", STATE_TTL_SECONDS)
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": f"openid email {SHEETS_SCOPE}",
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def pop_sheets_state(state: str) -> Optional[tuple[str, str]]:
    if not state.startswith(STATE_PREFIX):
        return None
    key = f"gsheet_oauth:{state}"
    raw = cache_get(key)
    cache_delete(key)
    if not raw or "|" not in raw:
        return None
    tenant_id, user_id = raw.split("|", 1)
    if not tenant_id or not user_id:
        return None
    return tenant_id, user_id


def finish_sheets_connect(db: Session, *, tenant_id, code: str) -> str:
    tokens = _exchange_code(code)
    refresh = tokens.get("refresh_token") or ""
    access = tokens.get("access_token") or ""
    if not access:
        raise SheetsError("Google no devolvió el permiso de la hoja.")
    email = _google_email(access)
    from app.application.billing.tenant_profile_service import get_or_create_tenant_profile

    profile = get_or_create_tenant_profile(db, tenant_id)
    if profile is None:
        raise SheetsError("No encontramos el negocio.")
    if refresh:
        profile.google_sheets_refresh_token = encrypt(refresh)
    elif not decrypt(profile.google_sheets_refresh_token or ""):
        raise SheetsError("Google no dejó el permiso guardado. Vuelve a conectar y acepta la hoja.")
    profile.google_sheets_email = email[:255]
    profile.google_sheets_last_error = None
    db.flush()
    _access_cache[str(tenant_id)] = (
        access,
        time.time() + max(60, int(tokens.get("expires_in") or 3600) - TOKEN_SKEW_SECONDS),
    )
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise SheetsError("No encontramos el negocio.")
    tenant.profile = profile
    _ensure_sheet(db, tenant, access)
    sync_open_orders(db, tenant)
    return email


def disconnect_sheets(profile: TenantProfile) -> None:
    profile.google_sheets_refresh_token = None
    profile.google_sheets_email = None
    profile.google_sheets_id = None
    profile.google_sheets_last_error = None
    profile.google_sheets_synced_at = None
    _access_cache.pop(str(profile.tenant_id), None)


def sync_order_sheet(db: Session, tenant: Tenant, order: Order) -> bool:
    """Deja el pedido en la hoja. Nunca tumba el guardado del pedido."""
    if order.status not in SYNC_STATUSES:
        return False
    profile = tenant.profile or db.query(TenantProfile).filter(TenantProfile.tenant_id == tenant.id).first()
    if profile is None or not decrypt(profile.google_sheets_refresh_token or ""):
        return False
    tenant.profile = profile
    try:
        access = _access_token(db, tenant)
        sheet_id = _ensure_sheet(db, tenant, access)
        _upsert_row(access, sheet_id, order)
        profile.google_sheets_last_error = None
        profile.google_sheets_synced_at = datetime.now(timezone.utc)
        return True
    except Exception as exc:
        profile.google_sheets_last_error = str(exc)[:240] or "Google no pudo actualizar la hoja."
        log.exception("No se pudo escribir el pedido en Google Sheets order=%s", order.id)
        return False


def sync_open_orders(db: Session, tenant: Tenant) -> dict[str, int]:
    wrote = 0
    failed = 0
    for order in list_orders(db, tenant.id):
        if order.status not in SYNC_STATUSES:
            continue
        if sync_order_sheet(db, tenant, order):
            wrote += 1
        else:
            profile = tenant.profile
            if profile and decrypt(profile.google_sheets_refresh_token or ""):
                failed += 1
    return {"wrote": wrote, "failed": failed}


def order_row(order: Order) -> list[str]:
    if order.invoice_id_type == "31":
        doc = "NIT"
    elif order.invoice_number:
        doc = "Cédula"
    else:
        doc = ""
    status = {
        STATUS_READY: "Pagado, listo para facturar",
        STATUS_DISPATCHED: "Despachado",
        STATUS_CANCELLED: "Cancelado",
    }.get(order.status, order.status)
    return [
        str(order.id),
        _sheet_date(order.created_at),
        order.invoice_name or order.customer or order.contact_name or "",
        order.contact_phone or "",
        doc,
        order.invoice_number or "",
        order.invoice_email or "",
        order.items or "",
        order.total or "",
        order.payment or "",
        order.delivery or "",
        order.tracking or "",
        status,
        "Sí" if order.invoice_done else "No",
    ]


def _sheet_date(value: Optional[datetime]) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(BOGOTA).strftime("%Y-%m-%d")


def _http(method: str, url: str, *, access: str, json: dict | None = None, params: dict | None = None) -> dict:
    with httpx.Client(timeout=15.0) as client:
        response = client.request(
            method,
            url,
            headers={"Authorization": f"Bearer {access}", "Accept": "application/json"},
            json=json,
            params=params,
        )
    if response.status_code >= 400:
        log.warning("Google Sheets %s %s", method, response.status_code)
        raise SheetsError("Google no pudo actualizar la hoja.")
    if not response.content:
        return {}
    return response.json()


def _exchange_code(code: str) -> dict[str, Any]:
    with httpx.Client(timeout=12.0) as client:
        response = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": settings.google_redirect_uri,
                "grant_type": "authorization_code",
            },
            headers={"Accept": "application/json"},
        )
    if response.status_code >= 400:
        log.warning("Google Sheets token error %s", response.status_code)
        raise SheetsError("No pudimos conectar la hoja de Google.")
    return response.json()


def _google_email(access_token: str) -> str:
    with httpx.Client(timeout=8.0) as client:
        response = client.get(GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
    if response.status_code >= 400:
        return ""
    return str(response.json().get("email") or "")


def _access_token(db: Session, tenant: Tenant) -> str:
    cached = _access_cache.get(str(tenant.id))
    if cached and cached[1] > time.time():
        return cached[0]
    profile = tenant.profile
    refresh = decrypt((profile.google_sheets_refresh_token if profile else "") or "")
    if not refresh:
        raise SheetsError("La hoja de Google no está conectada.")
    with httpx.Client(timeout=12.0) as client:
        response = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "refresh_token": refresh,
                "grant_type": "refresh_token",
            },
            headers={"Accept": "application/json"},
        )
    if response.status_code >= 400:
        raise SheetsError("Google pidió volver a conectar la hoja.")
    payload = response.json()
    access = payload.get("access_token") or ""
    if not access:
        raise SheetsError("Google pidió volver a conectar la hoja.")
    _access_cache[str(tenant.id)] = (
        access,
        time.time() + max(60, int(payload.get("expires_in") or 3600) - TOKEN_SKEW_SECONDS),
    )
    return access


def _ensure_sheet(db: Session, tenant: Tenant, access: str) -> str:
    profile = tenant.profile
    if profile is None:
        raise SheetsError("No encontramos el negocio.")
    sheet_id = (profile.google_sheets_id or "").strip()
    if sheet_id:
        try:
            _http("GET", f"{SHEETS_URL}/{sheet_id}", access=access, params={"fields": "spreadsheetId"})
            if _ensure_headers(access, sheet_id):
                _format_sheet(access, sheet_id)
            return sheet_id
        except SheetsError:
            sheet_id = ""
    created = _http(
        "POST",
        SHEETS_URL,
        access=access,
        json={"properties": {"title": SHEET_TITLE}, "sheets": [{"properties": {"title": TAB}}]},
    )
    sheet_id = str(created.get("spreadsheetId") or "").strip()
    if not sheet_id:
        raise SheetsError("Google no devolvió la hoja.")
    profile.google_sheets_id = sheet_id[:128]
    db.flush()
    _ensure_headers(access, sheet_id)
    _format_sheet(access, sheet_id, created)
    return sheet_id


def _range(a1: str) -> str:
    return quote(f"{TAB}!{a1}", safe="!")


def _ensure_headers(access: str, sheet_id: str) -> bool:
    current = _http("GET", f"{SHEETS_URL}/{sheet_id}/values/{_range(f'A1:{LAST_COL}1')}", access=access)
    values = current.get("values") or []
    if values and values[0] == HEADERS:
        return False
    _http(
        "PUT",
        f"{SHEETS_URL}/{sheet_id}/values/{_range(f'A1:{LAST_COL}1')}",
        access=access,
        params={"valueInputOption": "RAW"},
        json={"values": [HEADERS]},
    )
    return True


def _sheet_gid(access: str, sheet_id: str, created: Optional[dict] = None) -> int:
    sheets = (created or {}).get("sheets") or []
    if sheets:
        return int(((sheets[0] or {}).get("properties") or {}).get("sheetId") or 0)
    meta = _http("GET", f"{SHEETS_URL}/{sheet_id}", access=access, params={"fields": "sheets.properties"})
    for sheet in meta.get("sheets") or []:
        props = (sheet or {}).get("properties") or {}
        if props.get("title") == TAB:
            return int(props.get("sheetId") or 0)
    first = ((meta.get("sheets") or [{}])[0] or {}).get("properties") or {}
    return int(first.get("sheetId") or 0)


def _format_sheet(access: str, sheet_id: str, created: Optional[dict] = None) -> None:
    try:
        gid = _sheet_gid(access, sheet_id, created)
        requests: list[dict] = [
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": gid, "gridProperties": {"frozenRowCount": 1}},
                    "fields": "gridProperties.frozenRowCount",
                }
            },
            {
                "repeatCell": {
                    "range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1},
                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                    "fields": "userEnteredFormat.textFormat.bold",
                }
            },
        ]
        for index, width in enumerate(COLUMN_WIDTHS):
            requests.append(
                {
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": gid,
                            "dimension": "COLUMNS",
                            "startIndex": index,
                            "endIndex": index + 1,
                        },
                        "properties": {"pixelSize": width},
                        "fields": "pixelSize",
                    }
                }
            )
        _http(
            "POST",
            f"{SHEETS_URL}/{sheet_id}:batchUpdate",
            access=access,
            json={"requests": requests},
        )
    except SheetsError:
        log.warning("La hoja quedó creada, sin formato extra sheet=%s", sheet_id)


def _upsert_row(access: str, sheet_id: str, order: Order) -> None:
    current = _http("GET", f"{SHEETS_URL}/{sheet_id}/values/{_range('A:A')}", access=access)
    rows = current.get("values") or []
    target = ""
    order_id = str(order.id)
    for index, row in enumerate(rows, start=1):
        if row and row[0] == order_id:
            target = str(index)
            break
    values = [order_row(order)]
    if target:
        _http(
            "PUT",
            f"{SHEETS_URL}/{sheet_id}/values/{_range(f'A{target}:{LAST_COL}{target}')}",
            access=access,
            params={"valueInputOption": "RAW"},
            json={"values": values},
        )
        return
    _http(
        "POST",
        f"{SHEETS_URL}/{sheet_id}/values/{_range(f'A:{LAST_COL}')}:append",
        access=access,
        params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
        json={"values": values},
    )
