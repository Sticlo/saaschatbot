"""Citas en un calendario propio de Omitel, dentro del Google del negocio.

El dueño conecta Google una vez. Omitel crea el calendario «Citas» en esa cuenta y pone ahí
cada cita nueva, movida o cancelada. No lee ni cambia los demás eventos de la persona.
Ese permiso lo puede aceptar cualquier cuenta de Google: no hay que agregar clientes uno por uno.
Si atienden por videollamada, el enlace de Meet sale en el mismo evento.
Si Google no responde, la cita igual queda en la agenda de Omitel."""

from __future__ import annotations

import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote, urlencode

import httpx
from sqlalchemy.orm import Session

from app.application.appointments.appointment_service import BOGOTA
from app.config import settings
from app.domain.entities import Appointment, Tenant, TenantProfile
from app.infrastructure.cache.redis_client import cache_delete, cache_get, cache_set
from app.shared.core.secret_box import decrypt, encrypt

log = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
CALENDARS_URL = "https://www.googleapis.com/calendar/v3/calendars"
# Permiso estrecho: solo el calendario que crea Omitel. Google lo trata como no sensible,
# así cualquier cuenta puede conectar sin quedar en una lista de prueba.
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.app.created"
CALENDAR_SUMMARY = "Citas · Omitel"
STATE_PREFIX = "gcal_"
STATE_TTL_SECONDS = 600
TOKEN_SKEW_SECONDS = 60
UPCOMING_SYNC_DAYS = 30
UPCOMING_SYNC_LIMIT = 80

_access_cache: dict[str, tuple[str, float]] = {}


class CalendarError(Exception):
    pass


def calendar_available() -> bool:
    return bool((settings.google_client_id or "").strip() and (settings.google_client_secret or "").strip())


def calendar_status(profile: Optional[TenantProfile]) -> dict[str, Any]:
    connected = bool(profile and decrypt(profile.google_calendar_refresh_token or ""))
    return {
        "available": calendar_available(),
        "connected": connected,
        "email": (profile.google_calendar_email or "") if connected and profile is not None else "",
        "meet": bool(profile.google_calendar_meet) if connected and profile is not None else False,
    }


def start_calendar_connect(*, tenant_id, user_id) -> str:
    if not calendar_available():
        raise CalendarError("Google no está configurado en este servidor.")
    state = STATE_PREFIX + secrets.token_urlsafe(24)
    cache_set(f"gcal_oauth:{state}", f"{tenant_id}|{user_id}", STATE_TTL_SECONDS)
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": f"openid email {CALENDAR_SCOPE}",
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def pop_calendar_state(state: str) -> Optional[tuple[str, str]]:
    if not state.startswith(STATE_PREFIX):
        return None
    key = f"gcal_oauth:{state}"
    raw = cache_get(key)
    cache_delete(key)
    if not raw or "|" not in raw:
        return None
    tenant_id, user_id = raw.split("|", 1)
    if not tenant_id or not user_id:
        return None
    return tenant_id, user_id


def finish_calendar_connect(db: Session, *, tenant_id, code: str) -> str:
    tokens = _exchange_code(code)
    refresh = tokens.get("refresh_token") or ""
    access = tokens.get("access_token") or ""
    if not access:
        raise CalendarError("Google no devolvió el permiso del calendario.")
    email = _google_email(access)
    profile = db.query(TenantProfile).filter(TenantProfile.tenant_id == tenant_id).first()
    if profile is None:
        raise CalendarError("No encontramos el negocio.")
    if refresh:
        profile.google_calendar_refresh_token = encrypt(refresh)
    elif not decrypt(profile.google_calendar_refresh_token or ""):
        raise CalendarError("Google no dejó el permiso guardado. Vuelve a conectar y acepta el calendario.")
    profile.google_calendar_email = email[:255]
    db.flush()
    _access_cache[str(tenant_id)] = (access, time.time() + max(60, int(tokens.get("expires_in") or 3600) - TOKEN_SKEW_SECONDS))
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise CalendarError("No encontramos el negocio.")
    _ensure_calendar(db, tenant, access)
    sync_upcoming(db, tenant_id)
    return email


def disconnect_calendar(profile: TenantProfile) -> None:
    profile.google_calendar_refresh_token = None
    profile.google_calendar_email = None
    profile.google_calendar_meet = False
    _access_cache.pop(str(profile.tenant_id), None)


def set_calendar_meet(db: Session, profile: TenantProfile, enabled: bool) -> None:
    if not decrypt(profile.google_calendar_refresh_token or ""):
        raise CalendarError("Primero conecta el calendario de Google.")
    profile.google_calendar_meet = bool(enabled)
    db.flush()
    if enabled:
        sync_upcoming(db, profile.tenant_id)


def sync_appointment_calendar(
    db: Session,
    tenant: Tenant,
    appointment: Appointment,
    *,
    deleted: bool = False,
) -> None:
    """Deja la cita en el calendario. Nunca tumba el guardado de la cita."""
    profile = tenant.profile
    if profile is None or not decrypt(profile.google_calendar_refresh_token or ""):
        return
    from app.application.billing.plan_service import google_calendar_allowed

    if not google_calendar_allowed(db, tenant):
        return
    try:
        if deleted:
            _delete_event(db, tenant, appointment)
        else:
            _upsert_event(db, tenant, profile, appointment)
    except Exception:
        log.exception("No se pudo sincronizar la cita con Google Calendar appt=%s", appointment.id)


def sync_upcoming(db: Session, tenant_id) -> None:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        return
    now = datetime.now(timezone.utc)
    rows = (
        db.query(Appointment)
        .filter(
            Appointment.tenant_id == tenant_id,
            Appointment.ends_at > now,
            Appointment.starts_at < now + timedelta(days=UPCOMING_SYNC_DAYS),
        )
        .order_by(Appointment.starts_at.asc())
        .limit(UPCOMING_SYNC_LIMIT)
        .all()
    )
    for row in rows:
        sync_appointment_calendar(db, tenant, row)


def event_id_for(appointment: Appointment) -> str:
    return appointment.id.hex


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
        log.warning("Google Calendar token error %s", response.status_code)
        raise CalendarError("No pudimos conectar el calendario de Google.")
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
    refresh = decrypt((profile.google_calendar_refresh_token if profile else "") or "")
    if not refresh:
        raise CalendarError("El calendario no está conectado.")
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
        log.warning("Google Calendar refresh failed tenant=%s status=%s", tenant.id, response.status_code)
        if profile is not None and response.status_code in {400, 401}:
            disconnect_calendar(profile)
            db.flush()
        raise CalendarError("Hay que volver a conectar el calendario de Google.")
    payload = response.json()
    access = payload.get("access_token") or ""
    if not access:
        raise CalendarError("Google no renovó el permiso del calendario.")
    _access_cache[str(tenant.id)] = (
        access,
        time.time() + max(60, int(payload.get("expires_in") or 3600) - TOKEN_SKEW_SECONDS),
    )
    return access


def _events_url(calendar_id: str, event_id: str = "") -> str:
    base = f"{CALENDARS_URL}/{quote(calendar_id, safe='')}/events"
    return f"{base}/{quote(event_id, safe='')}" if event_id else base


def _ensure_calendar(db: Session, tenant: Tenant, token: str) -> str:
    profile = tenant.profile
    if profile is None:
        raise CalendarError("No encontramos el negocio.")
    calendar_id = (profile.google_calendar_id or "").strip()
    if calendar_id:
        existing = _calendar_request("GET", f"{CALENDARS_URL}/{quote(calendar_id, safe='')}", token)
        if existing.status_code < 400:
            return calendar_id
    created = _calendar_request(
        "POST",
        CALENDARS_URL,
        token,
        json={"summary": CALENDAR_SUMMARY, "timeZone": "America/Bogota"},
    )
    if created.status_code >= 400:
        log.warning("Google Calendar create failed tenant=%s status=%s", tenant.id, created.status_code)
        raise CalendarError("Google no dejó crear el calendario de citas.")
    calendar_id = str(created.json().get("id") or "").strip()
    if not calendar_id:
        raise CalendarError("Google no devolvió el calendario de citas.")
    profile.google_calendar_id = calendar_id[:255]
    db.flush()
    return calendar_id


def _calendar_request(method: str, url: str, token: str, *, json: Optional[dict] = None, params: Optional[dict] = None) -> httpx.Response:
    with httpx.Client(timeout=8.0) as client:
        return client.request(
            method,
            url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            json=json,
            params=params,
        )


def _event_body(tenant: Tenant, appointment: Appointment, *, with_meet: bool) -> dict[str, Any]:
    staff = appointment.staff.name if appointment.staff and appointment.staff.name else ""
    client = (appointment.client_name or "").strip() or "Cliente"
    summary = f"{client} · {staff}" if staff else client
    lines = [f"Cita en {tenant.business_name}"]
    if appointment.client_phone:
        lines.append(f"Teléfono: {appointment.client_phone}")
    if appointment.notes:
        lines.append(appointment.notes.strip()[:500])
    if appointment.meeting_url:
        lines.append(f"Enlace: {appointment.meeting_url}")
    body: dict[str, Any] = {
        "id": event_id_for(appointment),
        "summary": summary[:200],
        "description": "\n".join(lines)[:4000],
        "start": {"dateTime": appointment.starts_at.astimezone(BOGOTA).isoformat(), "timeZone": "America/Bogota"},
        "end": {"dateTime": appointment.ends_at.astimezone(BOGOTA).isoformat(), "timeZone": "America/Bogota"},
    }
    if appointment.meeting_url:
        body["location"] = appointment.meeting_url
    if with_meet:
        body["conferenceData"] = {
            "createRequest": {
                "requestId": appointment.id.hex,
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        }
    return body


def _meet_link(event: dict[str, Any]) -> str:
    link = str(event.get("hangoutLink") or "").strip()
    if link.startswith("https://"):
        return link
    for entry in (event.get("conferenceData") or {}).get("entryPoints") or []:
        uri = str(entry.get("uri") or "").strip()
        if entry.get("entryPointType") == "video" and uri.startswith("https://"):
            return uri
    return ""


def _wants_meet(profile: TenantProfile, appointment: Appointment) -> bool:
    return bool(profile.google_calendar_meet) and not (appointment.meeting_url or "").strip()


def _upsert_event(db: Session, tenant: Tenant, profile: TenantProfile, appointment: Appointment) -> None:
    token = _access_token(db, tenant)
    calendar_id = _ensure_calendar(db, tenant, token)
    events_url = _events_url(calendar_id)
    event_id = appointment.google_event_id or event_id_for(appointment)
    wants_meet = _wants_meet(profile, appointment)
    params = {"conferenceDataVersion": 1, "sendUpdates": "none"}
    body = _event_body(tenant, appointment, with_meet=wants_meet)
    if appointment.google_event_id:
        body.pop("id", None)
        response = _calendar_request(
            "PATCH",
            _events_url(calendar_id, event_id),
            token,
            json=body,
            params=params,
        )
        if response.status_code == 404:
            appointment.google_event_id = None
            response = _calendar_request("POST", events_url, token, json=_event_body(tenant, appointment, with_meet=wants_meet), params=params)
    else:
        response = _calendar_request("POST", events_url, token, json=body, params=params)
        if response.status_code == 409:
            response = _calendar_request("GET", _events_url(calendar_id, event_id), token, params={"conferenceDataVersion": 1})
            if response.status_code < 400:
                appointment.google_event_id = event_id
                patch = _event_body(tenant, appointment, with_meet=wants_meet and not _meet_link(response.json()))
                patch.pop("id", None)
                response = _calendar_request("PATCH", _events_url(calendar_id, event_id), token, json=patch, params=params)
    if response.status_code >= 400:
        log.warning("Google Calendar upsert failed appt=%s status=%s", appointment.id, response.status_code)
        return
    event = response.json()
    appointment.google_event_id = str(event.get("id") or event_id)
    if wants_meet:
        link = _meet_link(event) or _wait_for_meet(token, calendar_id, appointment.google_event_id)
        if link:
            appointment.meeting_url = link[:500]
            # El evento ya existe: se actualiza la descripción con el enlace, sin pedir otro Meet.
            follow = _event_body(tenant, appointment, with_meet=False)
            follow.pop("id", None)
            _calendar_request(
                "PATCH",
                _events_url(calendar_id, appointment.google_event_id),
                token,
                json=follow,
                params={"conferenceDataVersion": 1, "sendUpdates": "none"},
            )
    db.flush()


def _wait_for_meet(token: str, calendar_id: str, event_id: str) -> str:
    for _ in range(3):
        time.sleep(0.4)
        response = _calendar_request(
            "GET",
            _events_url(calendar_id, event_id),
            token,
            params={"conferenceDataVersion": 1},
        )
        if response.status_code < 400:
            link = _meet_link(response.json())
            if link:
                return link
    return ""


def _delete_event(db: Session, tenant: Tenant, appointment: Appointment) -> None:
    event_id = appointment.google_event_id or ""
    if not event_id:
        return
    token = _access_token(db, tenant)
    calendar_id = (tenant.profile.google_calendar_id if tenant.profile else "") or ""
    if not calendar_id:
        return
    response = _calendar_request(
        "DELETE",
        _events_url(calendar_id, event_id),
        token,
        params={"sendUpdates": "none"},
    )
    if response.status_code >= 400 and response.status_code != 404:
        log.warning("Google Calendar delete failed appt=%s status=%s", appointment.id, response.status_code)
