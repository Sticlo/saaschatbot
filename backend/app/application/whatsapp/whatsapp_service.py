from __future__ import annotations

import logging
import random
import re
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.shared.core.webhook_secrets import evolution_webhook_secret_for, secret_fingerprint
from app.shared.core.phone import (
    evolution_send_target,
    instance_name_for_tenant,
    is_lid_derived_phone,
    is_valid_whatsapp_phone,
    lid_digits_from_jid,
    normalize_phone,
    phone_to_evolution_number,
)
from app.domain.entities import (
    Conversation,
    ConversationStatus,
    Message,
    MessageDirection,
    MessageSource,
    MessageStatus,
    Tenant,
    WhatsAppSession,
    WhatsAppStatus,
)
from app.application.realtime.realtime_service import publish_message_event
from app.application.whatsapp.whatsapp_gateway import (
    WhatsAppGatewayError,
    connect_instance as gateway_connect,
    connection_state as gateway_connection_state,
    create_instance as gateway_create_instance,
    delete_instance as gateway_delete_instance,
    ensure_realtime_settings as gateway_ensure_realtime,
    ensure_webhook as gateway_ensure_webhook,
    fetch_instance as gateway_fetch_instance,
    gateway_request,
    instance_exists as gateway_instance_exists,
    logout_instance as gateway_logout_instance,
    mark_read as gateway_mark_read,
    restart_instance as gateway_restart_instance,
    refresh_qr as gateway_refresh_qr,
    send_text as gateway_send_text,
    send_typing as gateway_send_typing,
    send_image as gateway_send_image,
    send_document as gateway_send_document,
    send_voice as gateway_send_voice,
    uses_waha,
)
from app.application.whatsapp.messaging_policy import KIND_REPLY, ensure_can_message
from app.application.whatsapp.whatsapp_status import apply_session_status, can_send_whatsapp, resolve_whatsapp_status
from app.infrastructure.cache.redis_client import get_redis

# Alias para compatibilidad con handlers que capturan EvolutionAPIError
EvolutionAPIError = WhatsAppGatewayError

CONNECT_LOCK_TTL_SECONDS = 120
CONNECT_LOCK_WAIT_SECONDS = 60
# Regenerar QR / recrear instancia en ráfaga (device_removed + reescan) dispara bans.
QR_REGEN_COOLDOWN_SECONDS = 15 * 60


@contextmanager
def whatsapp_connect_lock(tenant_id: uuid.UUID) -> Iterator[bool]:
    """Una sola vinculación a la vez por negocio.

    Entrega False si otra petición ya estaba generando el QR: se espera a que termine y
    se usa su resultado, en vez de borrar y recrear la instancia dos veces en paralelo.
    """
    key = f"wa:connect_lock:{tenant_id}"
    token = uuid.uuid4().hex
    try:
        redis = get_redis()
        acquired = bool(redis.set(key, token, nx=True, ex=CONNECT_LOCK_TTL_SECONDS))
    except Exception:
        log.warning("Sin Redis para el candado de conexión tenant=%s", tenant_id, exc_info=True)
        yield True
        return

    if not acquired:
        deadline = time.monotonic() + CONNECT_LOCK_WAIT_SECONDS
        while time.monotonic() < deadline:
            try:
                if not redis.exists(key):
                    break
            except Exception:
                break
            time.sleep(0.5)
        yield False
        return

    try:
        yield True
    finally:
        try:
            if redis.get(key) in (token, token.encode()):
                redis.delete(key)
        except Exception:
            pass


PAIRING_CODE_TTL_SECONDS = 10 * 60
PAIRING_CODE_WAIT_SECONDS = 12
RECREATE_RETRY_WAITS = (0.5, 1.0, 1.5, 2.0, 3.0)
# Un clic más en «Conectar» dentro de esta ventana reusa el QR o el código vigente: recrear la
# instancia invalida lo que el dueño ya tiene en pantalla o está escaneando.
QR_REUSE_SECONDS = 60
PAIRING_CODE_REUSE_SECONDS = 120


def pairing_number(raw: str) -> Optional[str]:
    """Número con indicativo y sin «+», como lo pide WhatsApp para vincular con código."""
    phone = normalize_phone(raw or "")
    if not is_valid_whatsapp_phone(phone):
        return None
    return phone_to_evolution_number(phone)


def _pairing_key(tenant_id) -> str:
    return f"wa:pairing_code:{tenant_id}"


def _pairing_number_key(tenant_id) -> str:
    return f"wa:pairing_number:{tenant_id}"


def store_pairing_code(tenant_id, code: Optional[str], number: Optional[str] = None) -> None:
    try:
        redis = get_redis()
        if code:
            redis.set(_pairing_key(tenant_id), code, ex=PAIRING_CODE_TTL_SECONDS)
            if number:
                redis.set(_pairing_number_key(tenant_id), number, ex=PAIRING_CODE_REUSE_SECONDS)
        else:
            redis.delete(_pairing_key(tenant_id), _pairing_number_key(tenant_id))
    except Exception:
        log.warning("No se pudo guardar el código de vinculación tenant=%s", tenant_id)


def _recent_pairing_number(tenant_id) -> Optional[str]:
    try:
        raw = get_redis().get(_pairing_number_key(tenant_id))
    except Exception:
        return None
    if not raw:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)


def _link_attempt_in_progress(session: WhatsAppSession, tenant: Tenant, number: Optional[str]) -> bool:
    """El QR o el código que el dueño tiene en pantalla sigue vivo en Evolution."""
    if tenant.whatsapp_status != WhatsAppStatus.CONNECTING.value:
        return False
    if number:
        return _recent_pairing_number(tenant.id) == number and pairing_code_for(tenant.id) is not None
    if not session.qr_base64 or not session.qr_updated_at:
        return False
    updated = session.qr_updated_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - updated).total_seconds() < QR_REUSE_SECONDS


def pairing_code_for(tenant_id) -> Optional[str]:
    try:
        raw = get_redis().get(_pairing_key(tenant_id))
    except Exception:
        return None
    if not raw:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)


LINK_REJECTED = "rejected"
LINK_WRONG_NUMBER = "wrong_number"
LINK_ERROR_TTL_SECONDS = 30 * 60
# Un 401 tan cerca del QR/código es WhatsApp negando el enlace, no el dueño desvinculando.
LINK_ATTEMPT_WINDOW_SECONDS = 10 * 60


def phones_match(left: Optional[str], right: Optional[str]) -> bool:
    a = phone_to_evolution_number(normalize_phone(left or ""))
    b = phone_to_evolution_number(normalize_phone(right or ""))
    return bool(a and b and a == b)


def locked_whatsapp_phone(tenant: Tenant) -> Optional[str]:
    raw = (getattr(tenant, "whatsapp_phone_lock", None) or "").strip()
    if not raw:
        return None
    phone = normalize_phone(raw)
    return phone if is_valid_whatsapp_phone(phone) else None


def lock_whatsapp_phone(tenant: Tenant, phone: str) -> None:
    """Fija el único celular permitido (primera conexión o ops)."""
    normalized = normalize_phone(phone)
    if is_valid_whatsapp_phone(normalized):
        tenant.whatsapp_phone_lock = normalized


def assert_pairing_matches_lock(tenant: Tenant, pairing_phone: Optional[str]) -> None:
    """Si el negocio ya tiene número fijo, el código de vinculación debe ser de ese mismo."""
    lock = locked_whatsapp_phone(tenant)
    if not lock or not pairing_phone:
        return
    if not phones_match(lock, pairing_phone):
        raise WhatsAppGatewayError(
            f"Este negocio solo puede vincular el WhatsApp {lock}. "
            "No uses el celular personal de un asesor."
        )


def reject_wrong_whatsapp_number(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    attempted_phone: str,
) -> SessionRefreshResult:
    """Celular distinto al bloqueado: cortar Evolution ya, sin aceptar el vínculo ni borrar chats."""
    from app.shared.core.phone import jid_to_phone

    lock = locked_whatsapp_phone(tenant) or ""
    log.error(
        "WhatsApp número incorrecto rechazado tenant=%s lock=%s attempted=%s",
        tenant.id,
        lock,
        attempted_phone,
    )
    keep_conn = session.active_connection_id
    set_link_error(tenant.id, LINK_WRONG_NUMBER)
    store_pairing_code(tenant.id, None)
    mark_own_logout(tenant.id)
    release_whatsapp_link(tenant, session)
    db.flush()
    try:
        _teardown_gateway_instance(session)
    except Exception:
        log.exception("No se pudo tumbar Evolution tras número incorrecto tenant=%s", tenant.id)

    session.active_connection_id = keep_conn
    if lock:
        digits = phone_to_evolution_number(lock)
        session.bound_owner_jid = f"{digits}@s.whatsapp.net" if digits else None
    session.phone_number = None
    session.qr_base64 = None
    session.status = WhatsAppStatus.DISCONNECTED.value
    tenant.whatsapp_status = WhatsAppStatus.DISCONNECTED.value
    # No dejar la IA contestando si alguien metió otro celular.
    tenant.ai_global_enabled = False
    db.flush()

    try:
        from app.application.platform.incidents import record_incident

        record_incident(
            tenant.id,
            "whatsapp.wrong_number_rejected",
            (
                f"Se intentó vincular {attempted_phone} pero este negocio solo admite {lock or 'su número fijo'}. "
                "Vínculo rechazado; IA apagada."
            ),
            details={"attempted": attempted_phone, "lock": lock},
            throttle_scope=f"wa-wrong:{attempted_phone}",
        )
    except Exception:
        log.exception("No se pudo registrar incidente de número incorrecto tenant=%s", tenant.id)

    try:
        from app.application.realtime.realtime_service import publish_whatsapp_status

        publish_whatsapp_status(
            tenant.id,
            status=WhatsAppStatus.DISCONNECTED.value,
            qr_base64=None,
            phone_number=None,
            link_error=LINK_WRONG_NUMBER,
        )
    except Exception:
        pass

    return SessionRefreshResult(
        session=session,
        status_changed=True,
        phone_changed=True,
        binding_reset=False,
    )


def enforce_whatsapp_phone_lock(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    mapped_status: str,
    owner_jid: Optional[str],
) -> Optional[SessionRefreshResult]:
    """Antes de aceptar CONNECTED: rechaza otro número; si no hay lock, lo fija al primero que conecte."""
    from app.shared.core.phone import jid_to_phone

    if mapped_status != WhatsAppStatus.CONNECTED.value or not owner_jid:
        return None
    incoming = jid_to_phone(str(owner_jid))
    if not incoming or not is_valid_whatsapp_phone(incoming):
        return None
    lock = locked_whatsapp_phone(tenant)
    if lock and not phones_match(lock, incoming):
        return reject_wrong_whatsapp_number(
            db, tenant=tenant, session=session, attempted_phone=incoming
        )
    if not lock:
        lock_whatsapp_phone(tenant, incoming)
        log.info("WhatsApp phone lock fijado tenant=%s phone=%s", tenant.id, tenant.whatsapp_phone_lock)
    return None


def _link_error_key(tenant_id) -> str:
    return f"wa:link_error:{tenant_id}"


def set_link_error(tenant_id, reason: Optional[str]) -> None:
    try:
        redis = get_redis()
        if reason:
            redis.set(_link_error_key(tenant_id), reason, ex=LINK_ERROR_TTL_SECONDS)
        else:
            redis.delete(_link_error_key(tenant_id))
    except Exception:
        log.warning("No se pudo guardar el error de vinculación tenant=%s", tenant_id)


def link_error_for(tenant_id) -> Optional[str]:
    try:
        raw = get_redis().get(_link_error_key(tenant_id))
    except Exception:
        return None
    if not raw:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)


OWN_LOGOUT_TTL_SECONDS = 20


def _own_logout_key(tenant_id) -> str:
    return f"wa:own_logout:{tenant_id}"


def mark_own_logout(tenant_id) -> None:
    """El 401 que Evolution reporta tras nuestro propio logout no es un rechazo de WhatsApp."""
    try:
        get_redis().set(_own_logout_key(tenant_id), "1", ex=OWN_LOGOUT_TTL_SECONDS)
    except Exception:
        log.debug("No se pudo marcar el logout propio tenant=%s", tenant_id)


def _recent_own_logout(tenant_id) -> bool:
    try:
        return bool(get_redis().exists(_own_logout_key(tenant_id)))
    except Exception:
        return False


def is_rejected_link(session: WhatsAppSession, disconnect_code: Optional[int]) -> bool:
    """WhatsApp cortó con 401 un intento de vinculación que nunca llegó a conectar."""
    if disconnect_code != 401 or not session.qr_updated_at:
        return False
    if _recent_own_logout(session.tenant_id):
        return False
    started = session.qr_updated_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    if (datetime.now(timezone.utc) - started).total_seconds() > LINK_ATTEMPT_WINDOW_SECONDS:
        return False
    connected = session.last_connected_at
    if connected is not None and connected.tzinfo is None:
        connected = connected.replace(tzinfo=timezone.utc)
    return connected is None or connected < started


_LINK_REJECTION_HINTS = {
    "Invalid account signature": (
        "Baileys no aceptó la firma de la cuenta (HMAC). Es un tipo de cuenta que el parche no "
        "conoce: revisar accountType y deploy/evolution/patch-baileys-hosted.js, o actualizar Baileys."
    ),
    "Failed to verify account signature": (
        "Baileys no pudo verificar la firma del dispositivo. Revisar deviceType y "
        "deploy/evolution/patch-baileys-hosted.js, o actualizar Baileys."
    ),
    "Connection Failure": (
        "WhatsApp cortó sin error de Baileys: suele ser límite de vinculaciones del número, "
        "app desactualizada o número restringido."
    ),
}


def record_link_rejection(db: Session, tenant: Tenant, session: WhatsAppSession, code: Optional[int]) -> dict:
    """Deja el motivo exacto en auditoría y avisa al dev: una vinculación fallida es un cliente en riesgo."""
    from app.application.billing.tenant_service import log_audit
    from app.application.monitoring.dev_alerts import alert_dev
    from app.domain.entities import AuditLog
    from app.infrastructure.evolution.evolution_store import fetch_disconnection_detail

    evolution = fetch_disconnection_detail(settings.evolution_database_url, session.instance_name)
    data = evolution.get("data") or {}
    baileys_error = data.get("omitel") == "pairing-error"
    reason = str((data.get("reason") if baileys_error else None) or evolution.get("message") or "desconocido")
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    attempts = (
        db.query(AuditLog)
        .filter(
            AuditLog.tenant_id == tenant.id,
            AuditLog.action == "whatsapp.connect_started",
            AuditLog.created_at >= since,
        )
        .count()
    )
    details = {
        "mode": "codigo" if _recent_pairing_number(tenant.id) else "qr",
        "code": code,
        "reason": reason,
        "account_type": data.get("accountType"),
        "device_type": data.get("deviceType"),
        "baileys_error": baileys_error,
        "whatsapp_location": data.get("location"),
        "attempts_24h": attempts,
    }
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=None,
        action="whatsapp.link_rejected",
        details=details,
        message=f"WhatsApp rechazó la vinculación: {reason}",
    )
    hint = _LINK_REJECTION_HINTS.get(reason, "Motivo nuevo: revisar logs de Evolution ([omitel]) y actualizar Baileys.")
    alert_dev(
        f"wa-link-rejected:{tenant.id}",
        f"WhatsApp no pudo vincular a {tenant.business_name}",
        "\n".join(
            [
                f"Negocio: {tenant.business_name} ({tenant.id})",
                f"Motivo exacto: {reason}",
                f"Tipo de cuenta: {details['account_type']} · dispositivo: {details['device_type']}",
                f"Modo: {details['mode']} · intentos en 24 h: {attempts}",
                "",
                hint,
            ]
        ),
        severity="warning",
        throttle_seconds=1800,
    )
    return details


def extract_pairing_code(payload: Any) -> Optional[str]:
    if not isinstance(payload, dict):
        return None
    for source in (payload, payload.get("qrcode")):
        if isinstance(source, dict):
            code = source.get("pairingCode")
            if isinstance(code, str) and code.strip():
                return code.strip()
    return None


def _trusted_lid_alt_phone(
    alt_phone: str,
    *,
    lid_jid: str,
) -> str:
    phone = (alt_phone or "").strip()
    if not phone or not is_valid_whatsapp_phone(phone):
        return ""
    if is_lid_derived_phone(phone, lid_jid):
        return ""
    return normalize_phone(phone)


def _resolve_lid_send_recipient(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
) -> tuple[Conversation, str]:
    """Destino Evolution para chats @lid; solo sustituye por teléfono si es real."""
    if conversation.contact_jid and conversation.contact_jid.endswith("@lid"):
        if is_lid_derived_phone(conversation.contact_phone, conversation.contact_jid):
            lid_digits = lid_digits_from_jid(conversation.contact_jid)
            if lid_digits:
                conversation.contact_phone = f"lid:{lid_digits}"
                db.flush()

    recipient = evolution_send_target(conversation)
    if uses_waha() or not conversation.contact_jid or not conversation.contact_jid.endswith("@lid"):
        return conversation, recipient

    alt_phone = ""
    if session.active_connection_id:
        from app.application.conversations.contact_resolver_service import _load_link_maps

        lid_map, _ = _load_link_maps(
            db,
            tenant_id=tenant.id,
            whatsapp_connection_id=session.active_connection_id,
        )
        alt_phone = lid_map.get(conversation.contact_jid) or ""

    trusted = _trusted_lid_alt_phone(alt_phone, lid_jid=conversation.contact_jid)
    if not trusted:
        return conversation, recipient

    from app.application.sync.contact_identity_service import apply_identity_to_conversation
    from app.application.conversations.contact_resolver_service import (
        repair_duplicates_for_contact,
    )

    apply_identity_to_conversation(
        conversation,
        contact_phone=trusted,
        contact_name=conversation.contact_name,
        contact_jid=conversation.contact_jid,
    )
    if session.active_connection_id:
        canonical = repair_duplicates_for_contact(
            db,
            tenant_id=tenant.id,
            whatsapp_connection_id=session.active_connection_id,
            phone=trusted,
            lid_jid=conversation.contact_jid,
            instance_name=session.instance_name,
        )
        if canonical is not None and canonical.id != conversation.id:
            conversation = canonical
    return conversation, phone_to_evolution_number(trusted)

log = logging.getLogger(__name__)


@dataclass
class SessionRefreshResult:
    session: WhatsAppSession
    binding_reset: bool = False
    phone_changed: bool = False
    status_changed: bool = False

    @property
    def should_notify(self) -> bool:
        return self.status_changed or self.binding_reset or self.phone_changed

    @property
    def should_sync(self) -> bool:
        return (
            self.session.status == WhatsAppStatus.CONNECTED.value
            and (self.status_changed or self.binding_reset or self.phone_changed)
        )


def _webhook_url(tenant_id: uuid.UUID) -> str:
    return f"{settings.evolution_webhook_base_url()}/webhooks/evolution/{tenant_id}"


def ensure_evolution_webhook(
    session: WhatsAppSession,
    tenant_id: uuid.UUID,
    *,
    force: bool = False,
) -> None:
    """Re-registra webhook con URL alcanzable desde Evolution (omitido con WAHA/Meta)."""
    from app.application.whatsapp.meta_cloud_service import is_meta_session

    if uses_waha() or is_meta_session(session):
        return
    from app.infrastructure.cache.redis_client import get_redis

    webhook_url = _webhook_url(tenant_id)
    secret = evolution_webhook_secret_for(tenant_id)
    marker_key = f"webhook:secret-fp:{tenant_id}"
    fingerprint = secret_fingerprint(secret)
    try:
        secret_current = get_redis().get(marker_key) == fingerprint
    except Exception:
        secret_current = False
    if not force and secret_current:
        try:
            found = gateway_request(
                "GET",
                f"/webhook/find/{session.instance_name}",
                timeout=8.0,
            )
            if isinstance(found, dict):
                stored = str(found.get("url") or "").rstrip("/")
                expected = webhook_url.rstrip("/")
                if stored == expected and found.get("enabled"):
                    return
        except WhatsAppGatewayError:
            pass

    key = f"webhook:ensure:{tenant_id}"
    if not force and not get_redis().set(key, "1", nx=True, ex=120):
        return
    try:
        gateway_ensure_webhook(session.instance_name, webhook_url, secret)
        try:
            get_redis().set(marker_key, fingerprint)
        except Exception:
            pass
        log.info(
            "Webhook Evolution actualizado instancia=%s url=%s force=%s",
            session.instance_name,
            webhook_url,
            force,
        )
    except EvolutionAPIError as exc:
        log.warning("ensure_webhook %s: %s", session.instance_name, exc)


def get_or_create_session(db: Session, tenant: Tenant) -> WhatsAppSession:
    session = (
        db.query(WhatsAppSession)
        .filter(WhatsAppSession.tenant_id == tenant.id)
        .first()
    )
    if session:
        return session

    instance_name = instance_name_for_tenant(tenant.id)
    session = WhatsAppSession(
        tenant_id=tenant.id,
        instance_name=instance_name,
        status=WhatsAppStatus.DISCONNECTED.value,
    )
    db.add(session)
    db.flush()
    return session


def _extract_qr(payload: dict) -> Optional[str]:
    for key in ("base64", "qrcode", "code"):
        if isinstance(payload.get(key), str):
            return payload[key]
    qrcode = payload.get("qrcode")
    if isinstance(qrcode, dict):
        return qrcode.get("base64") or qrcode.get("code")
    return None


def _instance_needs_clean_qr(meta: Optional[dict]) -> bool:
    """Sesión vieja o logout — el QR falla en el celular si no se limpia."""
    if not meta:
        return False
    status = str(meta.get("connectionStatus") or meta.get("status") or "").lower()
    if status in {"close", "closed", "disconnected", "failed", "stopped"}:
        return True
    if meta.get("disconnectionReasonCode") in (401, 403, 428):
        return True
    disc = str(meta.get("disconnectionObject") or "")
    if "device_removed" in disc or '"conflict"' in disc:
        return True
    if status == "connecting" and meta.get("ownerJid"):
        return True
    return False


def _reset_gateway_instance_credentials(
    session: WhatsAppSession,
    *,
    webhook_url: str,
    webhook_secret: str,
    number: Optional[str] = None,
) -> None:
    """Borra credenciales atascadas. Logout falla si Evolution está en 'connecting'."""
    name = session.instance_name

    mark_own_logout(session.tenant_id)
    try:
        gateway_logout_instance(name)
    except WhatsAppGatewayError as exc:
        log.info("logout %s omitido (%s) — se recreará instancia", name, exc)

    try:
        gateway_delete_instance(name)
    except WhatsAppGatewayError as exc:
        if exc.status_code != 404:
            log.warning("delete %s: %s", name, exc)

    if settings.evolution_database_url and not uses_waha():
        from app.infrastructure.evolution.evolution_store import purge_instance_stored_data

        purge_instance_stored_data(settings.evolution_database_url, name)

    # Evolution suelta el nombre un momento después de borrar: crear de inmediato da 403
    # «name already in use» aunque la instancia ya no exista.
    for wait in (*RECREATE_RETRY_WAITS, None):
        try:
            gateway_create_instance(name, webhook_url, webhook_secret, number=number)
            log.info("Instancia %s recreada para QR limpio", name)
            return
        except WhatsAppGatewayError as exc:
            if exc.status_code not in (400, 403, 409):
                raise
            if gateway_instance_exists(name):
                try:
                    gateway_restart_instance(name)
                    log.info("Instancia %s reiniciada tras recreate fallido", name)
                except WhatsAppGatewayError as restart_exc:
                    log.warning("restart %s: %s", name, restart_exc)
                return
            if wait is None:
                raise
            log.info("Evolution aún no suelta %s (%s); reintento en %.1fs", name, exc.status_code, wait)
            time.sleep(wait)


def _prepare_instance_for_new_qr(
    session: WhatsAppSession,
    tenant: Tenant,
    *,
    webhook_url: str,
    webhook_secret: str,
    force: bool = False,
    number: Optional[str] = None,
) -> None:
    """Logout/borrado en Evolution para vincular otro celular sin error en el QR."""
    meta = None
    try:
        meta = gateway_fetch_instance(session.instance_name)
    except WhatsAppGatewayError:
        pass

    if not force and not _instance_needs_clean_qr(meta):
        return

    log.info(
        "Limpiando sesión WhatsApp instancia=%s (vincular celular nuevo, force=%s)",
        session.instance_name,
        force,
    )

    if uses_waha():
        try:
            gateway_logout_instance(session.instance_name)
        except WhatsAppGatewayError:
            pass
        try:
            gateway_delete_instance(session.instance_name)
            gateway_create_instance(session.instance_name, webhook_url, webhook_secret)
        except WhatsAppGatewayError as exc:
            log.warning("waha reset %s: %s", session.instance_name, exc)
    else:
        _reset_gateway_instance_credentials(
            session,
            webhook_url=webhook_url,
            webhook_secret=webhook_secret,
            number=number,
        )

    session.phone_number = None
    session.bound_owner_jid = None
    session.qr_base64 = None


def _qr_regen_key(tenant_id) -> str:
    return f"wa:qr_regen:{tenant_id}"


def mark_qr_regen(tenant_id) -> None:
    try:
        get_redis().set(_qr_regen_key(tenant_id), "1", ex=QR_REGEN_COOLDOWN_SECONDS)
    except Exception:
        log.debug("No se pudo marcar cooldown de QR tenant=%s", tenant_id, exc_info=True)


def qr_regen_on_cooldown(tenant_id) -> bool:
    try:
        return bool(get_redis().exists(_qr_regen_key(tenant_id)))
    except Exception:
        return False


def reconnect_session(db: Session, tenant: Tenant, *, pairing_phone: Optional[str] = None) -> WhatsAppSession:
    """Reconexión: regenera QR si Evolution no está vinculado."""
    session = get_or_create_session(db, tenant)
    try:
        refresh_session_status(db, tenant, session)
    except EvolutionAPIError:
        pass
    if tenant.whatsapp_status == WhatsAppStatus.CONNECTED.value:
        return session
    # Si acaban de pedir QR, reusa el vigente: recrear instancia otra vez parece thrash a Meta.
    if qr_regen_on_cooldown(tenant.id) and session.qr_base64:
        log.info(
            "QR en cooldown tenant=%s — se reusa el QR vigente (espere %ss)",
            tenant.id,
            QR_REGEN_COOLDOWN_SECONDS,
        )
        return session
    return start_connection(db, tenant, pairing_phone=pairing_phone)


def _wait_for_pairing_code(instance_name: str, number: str, connect_data: Any) -> Optional[str]:
    """Evolution pide el código a WhatsApp un momento después de crear la conexión."""
    code = extract_pairing_code(connect_data)
    deadline = time.monotonic() + PAIRING_CODE_WAIT_SECONDS
    while code is None and time.monotonic() < deadline:
        time.sleep(2)
        code = extract_pairing_code(gateway_connect(instance_name, number=number))
    return code


def start_connection(db: Session, tenant: Tenant, *, pairing_phone: Optional[str] = None) -> WhatsAppSession:
    """`pairing_phone`: vincular con código de 8 letras en vez de QR (el dueño solo tiene el celular)."""
    session = get_or_create_session(db, tenant)
    from app.application.whatsapp.meta_cloud_service import is_meta_session

    if is_meta_session(session):
        if (
            session.status == WhatsAppStatus.CONNECTED.value
            or tenant.whatsapp_status == WhatsAppStatus.CONNECTED.value
        ):
            raise WhatsAppGatewayError(
                "Este negocio usa WhatsApp oficial (Meta Cloud API). "
                "Vincula con POST /whatsapp/meta/connect, no con QR."
            )
        # Una cuenta que todavía puede usar QR vuelve a esa conexión si la oficial se cayó.
        session.provider = "evolution"
        session.meta_access_token = None
        meta = dict(session.metadata_json or {})
        meta.pop("official_migration", None)
        session.metadata_json = meta
        db.flush()
    assert_pairing_matches_lock(tenant, pairing_phone)
    number = pairing_number(pairing_phone) if pairing_phone else None
    if pairing_phone and number is None:
        raise WhatsAppGatewayError("Ese número no parece de WhatsApp. Escríbelo con indicativo, ej. +57 300 123 4567")

    from app.application.conversations.whatsapp_conversation_service import whatsapp_link_released

    released = whatsapp_link_released(session)
    try:
        refresh_session_status(db, tenant, session)
    except EvolutionAPIError:
        pass
    if tenant.whatsapp_status == WhatsAppStatus.CONNECTED.value:
        return session
    if _link_attempt_in_progress(session, tenant, number):
        log.info("Vinculación en curso instancia=%s: se reusa el QR/código vigente", session.instance_name)
        return session
    # Lo que sigue son varios segundos de llamadas a Evolution: sin soltar las filas del
    # negocio y la sesión, el webhook y el sondeo de estado se cruzan con esta transacción.
    db.commit()
    store_pairing_code(tenant.id, None)
    set_link_error(tenant.id, None)

    created_with_number = False
    try:
        instance_existed = gateway_instance_exists(session.instance_name)
        if not instance_existed:
            try:
                gateway_create_instance(
                    session.instance_name,
                    _webhook_url(tenant.id),
                    evolution_webhook_secret_for(tenant.id),
                    number=number,
                )
                created_with_number = number is not None
            except WhatsAppGatewayError as exc:
                if exc.status_code not in (400, 403, 409):
                    raise
                log.info("Instancia %s ya existe, reconectando", session.instance_name)
                instance_existed = True
        else:
            try:
                gateway_ensure_webhook(
                    session.instance_name,
                    _webhook_url(tenant.id),
                    evolution_webhook_secret_for(tenant.id),
                )
            except WhatsAppGatewayError as exc:
                log.warning("No se pudo actualizar webhook: %s", exc)
        try:
            gateway_ensure_realtime(session.instance_name)
        except Exception:
            pass
        # Evolution solo toma el número al abrir la conexión: con una ya abierta para QR,
        # hay que empezar de cero para que pida el código.
        _prepare_instance_for_new_qr(
            session,
            tenant,
            webhook_url=_webhook_url(tenant.id),
            webhook_secret=evolution_webhook_secret_for(tenant.id),
            force=(number is not None and not created_with_number) or (released and instance_existed),
            number=number,
        )
    except WhatsAppGatewayError:
        raise

    connect_data = gateway_connect(session.instance_name, number=number)
    qr = _extract_qr(connect_data if isinstance(connect_data, dict) else {})
    if not qr and isinstance(connect_data, dict):
        qr = _extract_qr(connect_data.get("qrcode", {}))
    pairing_code = _wait_for_pairing_code(session.instance_name, number, connect_data) if number else None

    # Evolution puede restaurar sesión sin QR (celular ya vinculado).
    try:
        refresh_session_status(db, tenant, session)
    except EvolutionAPIError:
        pass

    if tenant.whatsapp_status == WhatsAppStatus.CONNECTED.value:
        from app.application.realtime.realtime_service import publish_whatsapp_status

        publish_whatsapp_status(
            tenant.id,
            status=WhatsAppStatus.CONNECTED.value,
            qr_base64=None,
            phone_number=session.phone_number,
        )
        from app.application.sync.sync_scheduler import ensure_whatsapp_sync_after_connect

        ensure_whatsapp_sync_after_connect(tenant.id, force=True)
        return session

    session.status = WhatsAppStatus.CONNECTING.value
    session.qr_base64 = qr
    session.qr_updated_at = datetime.now(timezone.utc) if qr else None
    tenant.whatsapp_status = WhatsAppStatus.CONNECTING.value
    db.flush()
    if qr or pairing_code:
        mark_qr_regen(tenant.id)
    store_pairing_code(tenant.id, pairing_code, number)
    from app.application.realtime.realtime_service import publish_whatsapp_status

    publish_whatsapp_status(
        tenant.id,
        status=WhatsAppStatus.CONNECTING.value,
        qr_base64=qr,
        phone_number=session.phone_number,
        pairing_code=pairing_code,
    )
    if number and not pairing_code:
        raise WhatsAppGatewayError("WhatsApp no entregó el código de vinculación. Intenta de nuevo o usa el código QR.")
    return session


@dataclass
class GatewaySnapshot:
    state_payload: Any = None
    instance_meta: Optional[dict] = None
    reachable: bool = True


def fetch_gateway_snapshot(instance_name: str) -> GatewaySnapshot:
    """Lo que refresh_session_status pregunta a Evolution, para pedirlo sin tener la BD tomada."""
    try:
        state_payload = gateway_connection_state(instance_name)
    except WhatsAppGatewayError:
        return GatewaySnapshot(reachable=False)
    try:
        instance_meta = gateway_fetch_instance(instance_name)
    except WhatsAppGatewayError:
        instance_meta = None
    return GatewaySnapshot(state_payload=state_payload, instance_meta=instance_meta)


def refresh_session_status(
    db: Session,
    tenant: Tenant,
    session: WhatsAppSession,
    *,
    snapshot: Optional[GatewaySnapshot] = None,
) -> SessionRefreshResult:
    from app.application.whatsapp.meta_cloud_service import is_meta_session

    # Meta Cloud API no vive en el gateway de Evolution: consultarlo marcaría el número como caído por error.
    # Su estado lo lleva el webhook de Meta y el envío de mensajes.
    if is_meta_session(session):
        return SessionRefreshResult(session=session)

    previous_status = session.status
    phone_before = session.phone_number
    bound_before = session.bound_owner_jid
    binding_reset = False
    if snapshot is None:
        snapshot = fetch_gateway_snapshot(session.instance_name)
    state_payload = snapshot.state_payload
    if not snapshot.reachable:
        # Evolution no respondió: se marca caído pero se conserva la vinculación para reconectar.
        session.status = WhatsAppStatus.DISCONNECTED.value
        tenant.whatsapp_status = WhatsAppStatus.DISCONNECTED.value
        session.phone_number = None
        session.qr_base64 = None
        db.flush()
        return SessionRefreshResult(
            session=session,
            status_changed=previous_status != WhatsAppStatus.DISCONNECTED.value,
        )

    state = ""
    if isinstance(state_payload, dict):
        state = (
            state_payload.get("instance", {}).get("state")
            or state_payload.get("state")
            or state_payload.get("connectionStatus")
            or ""
        )

    owner = None
    if isinstance(state_payload, dict):
        instance_data = state_payload.get("instance") or state_payload
        if isinstance(instance_data, dict):
            owner = instance_data.get("owner") or instance_data.get("wuid")
        owner = owner or state_payload.get("owner") or state_payload.get("wuid")

    instance_meta = snapshot.instance_meta
    if instance_meta:
        meta_status = str(
            instance_meta.get("connectionStatus") or instance_meta.get("status") or ""
        ).lower()
        if meta_status in {"open", "working"}:
            state = "open"
        elif meta_status in {"close", "closed", "disconnected", "failed", "stopped"}:
            state = "close"
        elif meta_status == "scan_qr_code":
            state = "connecting"
        owner = owner or instance_meta.get("ownerJid") or instance_meta.get("owner")
        if uses_waha() and state == "connecting":
            qr = gateway_refresh_qr(session.instance_name)
            if qr:
                session.qr_base64 = qr
                session.qr_updated_at = datetime.now(timezone.utc)

    mapped = resolve_whatsapp_status(str(state), state_payload if isinstance(state_payload, dict) else {})
    from app.application.conversations.whatsapp_conversation_service import (
        needs_new_whatsapp_binding,
        should_ignore_stale_open_session,
        start_new_whatsapp_binding,
        ensure_whatsapp_binding_ready,
    )

    if should_ignore_stale_open_session(session, tenant, mapped):
        session.status = WhatsAppStatus.DISCONNECTED.value
        tenant.whatsapp_status = WhatsAppStatus.DISCONNECTED.value
        session.qr_base64 = None
        db.flush()
        return SessionRefreshResult(
            session=session,
            status_changed=previous_status != WhatsAppStatus.DISCONNECTED.value,
        )

    # Crítico: rechazar otro celular ANTES de borrar chats o marcar connected.
    locked_out = enforce_whatsapp_phone_lock(
        db,
        tenant=tenant,
        session=session,
        mapped_status=mapped,
        owner_jid=str(owner) if owner else None,
    )
    if locked_out is not None:
        return locked_out

    if needs_new_whatsapp_binding(
        session,
        mapped_status=mapped,
        owner_jid=str(owner) if owner else None,
    ):
        start_new_whatsapp_binding(
            db,
            tenant=tenant,
            session=session,
            instance_name=session.instance_name,
            owner_jid=str(owner) if owner else None,
        )
        binding_reset = True
    else:
        ensure_whatsapp_binding_ready(
            db,
            tenant=tenant,
            session=session,
            owner_jid=str(owner) if owner else None,
        )

    apply_session_status(
        session,
        tenant,
        mapped,
        owner_jid=str(owner) if owner else None,
    )

    phone_changed = phone_before != session.phone_number or (
        bound_before != session.bound_owner_jid and session.bound_owner_jid is not None
    )
    status_changed = mapped != previous_status
    result = SessionRefreshResult(
        session=session,
        binding_reset=binding_reset,
        phone_changed=phone_changed,
        status_changed=status_changed,
    )

    if result.should_notify:
        from app.application.realtime.realtime_service import publish_whatsapp_status

        publish_whatsapp_status(
            tenant.id,
            status=mapped,
            qr_base64=session.qr_base64,
            phone_number=session.phone_number,
        )
    db.flush()
    return result


def release_whatsapp_link(tenant: Tenant, session: WhatsAppSession) -> None:
    """Corta el transporte sin borrar chats ni asignaciones del panel.

    Se suelta el dueño y el teléfono para que un «open» viejo de Evolution no vuelva a
    conectar solo. La identidad de la conexión se conserva: al volver el mismo número,
    los chats del panel siguen ahí.
    """
    from app.application.whatsapp.meta_cloud_service import is_meta_session

    session.bound_owner_jid = None
    session.phone_number = None
    session.qr_base64 = None
    session.status = WhatsAppStatus.DISCONNECTED.value
    session.last_disconnected_at = datetime.now(timezone.utc)
    tenant.whatsapp_status = WhatsAppStatus.DISCONNECTED.value
    if is_meta_session(session):
        session.meta_access_token = None


def _teardown_gateway_instance(session: WhatsAppSession) -> None:
    from app.application.whatsapp.meta_cloud_service import is_meta_session

    if is_meta_session(session):
        # Cloud API: no hay instancia Baileys que borrar; el número sigue en el WABA.
        return

    mark_own_logout(session.tenant_id)
    try:
        gateway_logout_instance(session.instance_name)
    except WhatsAppGatewayError as exc:
        log.warning("WhatsApp logout failed for %s: %s", session.instance_name, exc)

    # Borrar la instancia para que Evolution deje de emitir webhooks aunque el
    # logout haya fallado — si no, la IA sigue contestando "desvinculada".
    try:
        gateway_delete_instance(session.instance_name)
    except WhatsAppGatewayError as exc:
        if exc.status_code != 404:
            log.warning("WhatsApp delete instance failed for %s: %s", session.instance_name, exc)


def release_whatsapp_for_lapsed_trial(db: Session, tenant: Tenant) -> bool:
    """Prueba vencida sin pago: libera la conexión del servidor; chats, pedidos y configuración se conservan."""
    session = db.query(WhatsAppSession).filter(WhatsAppSession.tenant_id == tenant.id).first()
    if session is None:
        return False
    release_whatsapp_link(tenant, session)
    db.flush()
    _teardown_gateway_instance(session)
    return True


def disconnect_session(db: Session, tenant: Tenant, session: WhatsAppSession) -> None:
    release_whatsapp_link(tenant, session)
    db.flush()
    # El QR es transporte, no propiedad de los chats. Conservar historial, notas y assigned_user_id.
    _teardown_gateway_instance(session)
    db.flush()


def typing_delay_ms(text: str) -> int:
    """Lo que tardaría una persona rápida en escribirlo: un mensaje instantáneo delata al bot."""
    cap = settings.ai_typing_max_ms
    if cap <= 0:
        return 0
    # Una pausa siempre exacta para el mismo largo también delata al bot.
    return min(cap, int((1200 + 25 * len(text.strip())) * random.uniform(0.85, 1.2)))


def media_gap_seconds() -> float:
    """Hueco entre fotos/PDF del bot: una ráfaga de imágenes es de las señales que más castiga Meta."""
    gap_ms = int(getattr(settings, "ai_media_gap_ms", 0) or 0)
    if gap_ms <= 0:
        return 0.0
    return (gap_ms / 1000.0) * random.uniform(0.85, 1.25)


def wait_bot_media_gap(*, sleep=time.sleep) -> None:
    wait = media_gap_seconds()
    if wait > 0:
        sleep(wait)


_SPLIT_LEVELS = (r"\n", r"(?<=[.!?…])\s+", r"\s+")


def _split_block(text: str, limit: int, level: int = 0) -> list[str]:
    if len(text) <= limit:
        return [text]
    if level >= len(_SPLIT_LEVELS):
        return [text[i : i + limit] for i in range(0, len(text), limit)]
    joiner = "\n" if level == 0 else " "
    parts: list[str] = []
    current = ""
    for unit in (u.strip() for u in re.split(_SPLIT_LEVELS[level], text)):
        if not unit:
            continue
        for piece in _split_block(unit, limit, level + 1):
            if current and len(current) + len(joiner) + len(piece) > limit:
                parts.append(current)
                current = piece
            else:
                current = f"{current}{joiner}{piece}" if current else piece
    if current:
        parts.append(current)
    return parts


def split_for_whatsapp(text: str, limit: Optional[int] = None) -> list[str]:
    """Un mensaje larguísimo no lo escribe una persona: se parte por párrafos, líneas o frases."""
    text = text.strip()
    limit = limit if limit is not None else settings.ai_max_message_chars
    if limit <= 0 or len(text) <= limit:
        return [text]
    parts: list[str] = []
    current = ""
    for block in (b.strip() for b in re.split(r"\n\s*\n", text)):
        if not block:
            continue
        for piece in _split_block(block, limit):
            if current and len(current) + 2 + len(piece) > limit:
                parts.append(current)
                current = piece
            else:
                current = f"{current}\n\n{piece}" if current else piece
    if current:
        parts.append(current)
    return parts


def _bot_sends_key(instance_name: str) -> str:
    return f"wa:bot_sends:{instance_name}"


def wait_for_bot_send_slot(
    instance_name: str,
    *,
    tenant=None,
    sleep=time.sleep,
) -> None:
    """Ráfagas de envío marcan el número: pasado el tope por minuto, la IA espera turno."""
    from app.application.whatsapp.viral_pace_service import bot_send_cap

    cap = bot_send_cap(tenant=tenant)
    if cap <= 0:
        return
    key = _bot_sends_key(instance_name)
    deadline = time.monotonic() + settings.ai_send_queue_max_wait_seconds
    try:
        client = get_redis()
        while True:
            now = time.time()
            client.zremrangebyscore(key, 0, now - 60)
            # Pasada la espera máxima se envía igual: un cliente sin respuesta es peor que una ráfaga.
            if client.zcard(key) < cap or time.monotonic() >= deadline:
                client.zadd(key, {f"{now}:{uuid.uuid4().hex}": now})
                client.expire(key, 120)
                return
            oldest = client.zrange(key, 0, 0, withscores=True)
            wait = oldest[0][1] + 60 - now if oldest else 1.0
            sleep(min(max(wait, 0.5), 5.0))
    except Exception:
        log.debug("Sin control de ritmo de envío instance=%s", instance_name, exc_info=True)


def _contact_jid(conversation: Conversation) -> str:
    jid = conversation.contact_jid or ""
    return jid if "@" in jid else f"{phone_to_evolution_number(conversation.contact_phone)}@s.whatsapp.net"


# conversación → cuándo empezó a verse «escribiendo…» (la respuesta se piensa y se envía en el mismo job).
_typing_since: dict[uuid.UUID, float] = {}


def start_typing(db: Session, *, session: WhatsAppSession, conversation: Conversation) -> None:
    """Leído y «escribiendo…» mientras la IA piensa: un silencio de varios segundos se siente a bot."""
    budget = settings.ai_thinking_typing_ms
    from app.application.whatsapp.meta_cloud_service import is_meta_session

    if budget <= 0 or uses_waha() or is_meta_session(session):
        if budget > 0 and is_meta_session(session):
            mark_customer_messages_read(db, session=session, conversation=conversation)
        return
    mark_customer_messages_read(db, session=session, conversation=conversation)
    _typing_since[conversation.id] = time.monotonic()
    instance, jid = session.instance_name, _contact_jid(conversation)

    def show() -> None:
        try:
            gateway_send_typing(instance, jid, delay_ms=budget, session=session)
        except Exception:
            log.debug("No se pudo mostrar escribiendo… instance=%s", instance, exc_info=True)

    threading.Thread(target=show, daemon=True, name="ai-typing").start()


def remaining_typing_ms(conversation_id: uuid.UUID, typing_ms: int) -> int:
    """Lo que ya se vio «escribiendo…» mientras pensaba se descuenta de la pausa antes de enviar."""
    since = _typing_since.pop(conversation_id, None)
    elapsed_ms = int((time.monotonic() - since) * 1000) if since is not None else 0
    # Más que el tope: ese «escribiendo…» ya se apagó (o era de una respuesta que nunca salió).
    if since is None or elapsed_ms > settings.ai_thinking_typing_ms:
        return typing_ms
    return max(0, typing_ms - elapsed_ms)


def mark_customer_messages_read(
    db: Session, *, session: WhatsAppSession, conversation: Conversation
) -> None:
    """Leído → escribiendo… → respuesta, como una persona; no se vuelve a marcar lo ya respondido."""
    if not settings.ai_mark_read_before_reply:
        return
    from sqlalchemy import func

    last_out = (
        db.query(func.max(Message.created_at))
        .filter(Message.conversation_id == conversation.id, Message.direction == MessageDirection.OUT.value)
        .scalar()
    )
    query = db.query(Message.evolution_message_id).filter(
        Message.conversation_id == conversation.id,
        Message.direction == MessageDirection.IN.value,
        Message.evolution_message_id.isnot(None),
    )
    if last_out is not None:
        query = query.filter(Message.created_at > last_out)
    ids = [row[0].split(":", 1)[0] for row in query.order_by(Message.created_at.desc()).limit(20) if row[0]]
    if not ids:
        return
    try:
        gateway_mark_read(
            session.instance_name, _contact_jid(conversation), ids, session=session
        )
    except Exception:
        log.debug("No se pudo marcar leído conv=%s", conversation.id, exc_info=True)


def send_text_message(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    text: str,
    source: str,
    reply_to: Optional[Message] = None,
    verbatim: bool = False,
    kind: str = KIND_REPLY,
) -> Message:
    """`verbatim`: lo escribió el dueño (un atajo) y sale en un solo mensaje aunque sea largo.
    `kind`: KIND_UTILITY para avisos de algo que el cliente pidió (cita, pedido), que pueden salir
    pasadas las 24 horas."""
    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise EvolutionAPIError(reason)
    ensure_can_message(db, conversation, kind=kind)

    if not conversation.contact_jid and not is_valid_whatsapp_phone(conversation.contact_phone):
        raise EvolutionAPIError(
            "No se puede enviar a este contacto — número inválido. "
            "Pide que te escriba de nuevo por WhatsApp."
        )

    conversation, recipient = _resolve_lid_send_recipient(
        db,
        tenant=tenant,
        session=session,
        conversation=conversation,
    )

    quoted_id = (reply_to.evolution_message_id or "").split(":", 1)[0] if reply_to is not None else ""
    quoted_body = (reply_to.body or "")[:1000] if quoted_id else ""
    quoted = None
    if quoted_id:
        jid = recipient if "@" in recipient else f"{phone_to_evolution_number(recipient)}@s.whatsapp.net"
        quoted = {
            "key": {"id": quoted_id, "remoteJid": jid, "fromMe": reply_to.direction == MessageDirection.OUT.value},
            "message": {"conversation": quoted_body},
        }

    from app.application.messaging.message_service import extract_whatsapp_message_id

    is_bot = source == MessageSource.BOT.value
    if is_bot and not verbatim:
        from app.application.messaging.message_service import without_copied_file_marker

        cleaned = without_copied_file_marker(text)
        if cleaned != (text or "").strip():
            log.warning(
                "IA intentó mandar el nombre de un archivo como texto conv=%s",
                conversation.id,
            )
        text = cleaned
        if not text:
            raise EvolutionAPIError("La IA no adjuntó el archivo; no se envía solo el nombre.")
    if is_bot:
        mark_customer_messages_read(db, session=session, conversation=conversation)
    parts = split_for_whatsapp(text) if is_bot and not verbatim else [text]
    message: Optional[Message] = None
    for index, part in enumerate(parts):
        first = index == 0
        typing_ms = 0
        if is_bot:
            wait_for_bot_send_slot(session.instance_name, tenant=tenant)
            typing_ms = typing_delay_ms(part)
            if first:
                typing_ms = remaining_typing_ms(conversation.id, typing_ms)
        result = gateway_send_text(
            session.instance_name,
            recipient,
            part,
            typing_ms=typing_ms,
            quoted=quoted if first else None,
            session=session,
        )
        evolution_id = extract_whatsapp_message_id(result)
        message = Message(
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            direction=MessageDirection.OUT.value,
            source=source,
            body=part,
            status=MessageStatus.SENT.value,
            evolution_message_id=str(evolution_id) if evolution_id else None,
            quoted_evolution_id=(quoted_id or None) if first else None,
            quoted_body=(quoted_body or None) if first else None,
        )
        conversation.last_message_at = datetime.now(timezone.utc)
        message = _save_outbound(db, message)
        publish_message_event(tenant, conversation, message, event_type="message.out")
    return message


def _save_outbound(db: Session, message: Message) -> Message:
    """El eco del envío llega por webhook casi a la vez y puede guardarlo primero como si lo hubiera
    escrito el dueño desde el celular: aquí se adopta esa fila con el origen real (IA o panel)."""
    try:
        with db.begin_nested():
            db.add(message)
            db.flush()
        return message
    except IntegrityError:
        if not message.evolution_message_id:
            raise
    existing = (
        db.query(Message)
        .filter(
            Message.tenant_id == message.tenant_id,
            Message.evolution_message_id == message.evolution_message_id,
        )
        .one()
    )
    existing.source = message.source
    existing.quoted_evolution_id = existing.quoted_evolution_id or message.quoted_evolution_id
    existing.quoted_body = existing.quoted_body or message.quoted_body
    db.flush()
    return existing


def send_image_message(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    image_path: str,
    caption: str = "",
    source: str,
) -> Message:
    from app.application.outbound.tenant_asset_service import read_asset_base64

    b64, mime = read_asset_base64(image_path, tenant_id=tenant.id)
    return send_image_data_message(
        db,
        tenant=tenant,
        session=session,
        conversation=conversation,
        data_b64=b64,
        mimetype=mime,
        filename=image_path.rsplit("/", 1)[-1],
        caption=caption,
        source=source,
    )


def send_image_data_message(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    data_b64: str,
    mimetype: str,
    filename: str,
    caption: str = "",
    source: str,
) -> Message:
    """Una foto que no está guardada en el negocio (la que el dueño pega en el chat)."""
    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise EvolutionAPIError(reason)
    ensure_can_message(db, conversation)

    conversation, recipient = _prepare_outbound_recipient(
        db, tenant=tenant, session=session, conversation=conversation
    )
    if source == MessageSource.BOT.value:
        wait_for_bot_send_slot(session.instance_name, tenant=tenant)
        wait_bot_media_gap()
    result = gateway_send_image(
        session.instance_name,
        recipient,
        data_b64=data_b64,
        mimetype=mimetype,
        filename=filename,
        caption=caption[:1024],
        session=session,
    )
    evolution_id = _extract_evolution_id(result)
    display_body = f"[Imagen]\n{caption}".strip() if caption else "[Imagen]"
    return _record_outbound_message(
        db,
        tenant=tenant,
        conversation=conversation,
        body=display_body[:4096],
        source=source,
        evolution_id=evolution_id,
    )


def send_voice_data_message(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    data_b64: str,
    mimetype: str,
    source: str,
) -> Message:
    """Nota de voz grabada en el panel: le llega al cliente como si la hubieras grabado en WhatsApp."""
    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise EvolutionAPIError(reason)
    ensure_can_message(db, conversation)

    conversation, recipient = _prepare_outbound_recipient(
        db, tenant=tenant, session=session, conversation=conversation
    )
    result = gateway_send_voice(
        session.instance_name,
        recipient,
        data_b64=data_b64,
        mimetype=mimetype,
        session=session,
    )
    evolution_id = _extract_evolution_id(result)
    if evolution_id:
        from app.application.messaging.media_cache import save_media_from_webhook

        save_media_from_webhook(str(tenant.id), evolution_id, data_b64, media_type="audio", mimetype=mimetype)
    return _record_outbound_message(
        db,
        tenant=tenant,
        conversation=conversation,
        body="[audio]",
        source=source,
        evolution_id=evolution_id,
    )


def send_document_data_message(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    data_b64: str,
    mimetype: str,
    file_name: str,
    caption: str = "",
    source: str,
) -> Message:
    """Archivo que el dueño adjunta en el chat (PDF, Word, Excel…): se manda tal cual y queda para abrirlo luego."""
    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise EvolutionAPIError(reason)
    ensure_can_message(db, conversation)

    conversation, recipient = _prepare_outbound_recipient(
        db, tenant=tenant, session=session, conversation=conversation
    )
    result = gateway_send_document(
        session.instance_name,
        recipient,
        data_b64=data_b64,
        mimetype=mimetype,
        filename=file_name,
        caption=caption[:1024],
        session=session,
    )
    evolution_id = _extract_evolution_id(result)
    if evolution_id:
        from app.application.messaging.media_cache import save_media_from_webhook

        save_media_from_webhook(str(tenant.id), evolution_id, data_b64, media_type="document", mimetype=mimetype)
    body = "\n".join(p for p in ("[document]", file_name, caption.strip()) if p)
    return _record_outbound_message(
        db,
        tenant=tenant,
        conversation=conversation,
        body=body[:4096],
        source=source,
        evolution_id=evolution_id,
    )


def send_document_message(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
    file_path: str,
    file_name: str,
    source: str,
    caption: str = "",
) -> Message:
    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise EvolutionAPIError(reason)
    ensure_can_message(db, conversation)

    conversation, recipient = _prepare_outbound_recipient(
        db, tenant=tenant, session=session, conversation=conversation
    )
    from app.application.outbound.tenant_asset_service import read_asset_base64

    b64, mime = read_asset_base64(file_path, tenant_id=tenant.id)
    if source == MessageSource.BOT.value:
        wait_for_bot_send_slot(session.instance_name, tenant=tenant)
        wait_bot_media_gap()
    result = gateway_send_document(
        session.instance_name,
        recipient,
        data_b64=b64,
        mimetype=mime,
        filename=file_name,
        caption=caption[:1024],
        session=session,
    )
    return _record_outbound_message(
        db,
        tenant=tenant,
        conversation=conversation,
        # Sin «[document]»: ese prefijo haría que el panel intente descargarlo de WhatsApp.
        body="\n".join(p for p in (f"📄 {file_name}", caption.strip()) if p)[:4096],
        source=source,
        evolution_id=_extract_evolution_id(result),
    )


def _extract_evolution_id(result: dict) -> Optional[str]:
    from app.application.messaging.message_service import extract_whatsapp_message_id

    return extract_whatsapp_message_id(result)


def _prepare_outbound_recipient(
    db: Session,
    *,
    tenant: Tenant,
    session: WhatsAppSession,
    conversation: Conversation,
) -> tuple[Conversation, str]:
    if not conversation.contact_jid and not is_valid_whatsapp_phone(conversation.contact_phone):
        raise EvolutionAPIError(
            "No se puede enviar a este contacto — número inválido. "
            "Pide que te escriba de nuevo por WhatsApp."
        )

    return _resolve_lid_send_recipient(
        db,
        tenant=tenant,
        session=session,
        conversation=conversation,
    )


def _record_outbound_message(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    body: str,
    source: str,
    evolution_id: Optional[str],
) -> Message:
    message = Message(
        tenant_id=tenant.id,
        conversation_id=conversation.id,
        direction=MessageDirection.OUT.value,
        source=source,
        body=body,
        status=MessageStatus.SENT.value,
        evolution_message_id=evolution_id,
    )
    conversation.last_message_at = datetime.now(timezone.utc)
    message = _save_outbound(db, message)
    publish_message_event(tenant, conversation, message, event_type="message.out")
    return message
