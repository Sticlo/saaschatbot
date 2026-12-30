"""Correo que sale del buzón de la empresa, no de Omitel.

Sirve para que el equipo sepa que una venta ya se cerró por WhatsApp. El modo manual
lo envía una persona. El modo IA lo envía cuando el pedido queda listo.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import smtplib
import socket
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr

from sqlalchemy.orm import Session

from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
from app.application.orders.order_service import STATUS_DISPATCHED, STATUS_READY, is_cash_on_delivery
from app.domain.entities import Order, Tenant, TenantProfile
from app.shared.core.secret_box import decrypt, encrypt

log = logging.getLogger(__name__)

MODE_MANUAL = "manual"
MODE_AI = "ai"
MODES = (MODE_MANUAL, MODE_AI)
PROVIDERS = {
    "microsoft": ("smtp.office365.com", 587),
    "google": ("smtp.gmail.com", 587),
    "zoho": ("smtp.zoho.com", 587),
    "other": None,
}
ALLOWED_PORTS = {465, 587}
MAX_RECIPIENTS = 5
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
LOGIN_ERROR = "No pudimos entrar al correo. Revisa el correo, la clave y que el envío esté activo."
SEND_ERROR = "No se pudo enviar el correo. Revisa la conexión del buzón."


class MailError(ValueError):
    pass


def connection_view(profile: TenantProfile) -> dict:
    connected = bool(profile.mail_from and profile.mail_password and profile.mail_host)
    return {
        "connected": connected,
        "provider": profile.mail_provider or "",
        "from_email": profile.mail_from or "",
        "host": profile.mail_host or "",
        "port": int(profile.mail_port or 587),
        "mode": profile.mail_mode if profile.mail_mode in MODES else MODE_MANUAL,
        "recipients": list(profile.mail_recipients or []),
        "last_error": profile.mail_last_error or "",
    }


def save_settings(profile: TenantProfile, *, mode: str, recipients: list[str]) -> dict:
    if mode not in MODES:
        raise MailError("Elige si el correo lo envía una persona o la IA.")
    profile.mail_mode = mode
    profile.mail_recipients = _clean_recipients(recipients)
    return connection_view(profile)


def connect(
    profile: TenantProfile,
    *,
    provider: str,
    from_email: str,
    password: str,
    host: str = "",
    port: int = 587,
    username: str = "",
) -> dict:
    provider = (provider or "").strip().lower()
    if provider not in PROVIDERS:
        raise MailError("Elige Microsoft 365, Google, Zoho u otro proveedor.")
    email = _clean_email(from_email, "Escribe el correo de la empresa.")
    secret = (password or "").strip()
    if not secret:
        raise MailError("Escribe la clave del correo.")
    if len(secret) > 200:
        raise MailError("La clave es demasiado larga.")
    preset = PROVIDERS[provider]
    if preset:
        mail_host, mail_port = preset
    else:
        mail_host = _clean_host(host)
        mail_port = int(port or 587)
        if mail_port not in ALLOWED_PORTS:
            raise MailError("Usa el puerto 587 o el 465.")
    _assert_public_host(mail_host)
    user = (username or email).strip()[:180] or email
    _probe(mail_host, mail_port, user, secret)
    profile.mail_provider = provider
    profile.mail_from = email
    profile.mail_username = user
    profile.mail_host = mail_host
    profile.mail_port = mail_port
    profile.mail_password = encrypt(secret)
    profile.mail_last_error = None
    if profile.mail_mode not in MODES:
        profile.mail_mode = MODE_MANUAL
    return connection_view(profile)


def disconnect(profile: TenantProfile) -> dict:
    profile.mail_provider = ""
    profile.mail_from = ""
    profile.mail_username = ""
    profile.mail_host = ""
    profile.mail_port = 587
    profile.mail_password = None
    profile.mail_last_error = None
    return connection_view(profile)


def send_test(profile: TenantProfile) -> dict:
    recipients = _ready_recipients(profile)
    deliver(
        profile,
        recipients,
        "Prueba del correo de la empresa",
        "Este es un correo de prueba. Sale del buzón de tu empresa, no de Omitel.",
    )
    profile.mail_last_error = None
    return connection_view(profile)


def maybe_send_sale_notice(db: Session, tenant: Tenant, order: Order) -> bool:
    """En modo IA, avisa al equipo cuando la venta queda cerrada. False si no salió."""
    if order.status not in (STATUS_READY, STATUS_DISPATCHED):
        return False
    if order.mail_notice_sent_at is not None:
        return False
    profile = get_or_create_tenant_profile(db, tenant.id)
    if profile.mail_mode != MODE_AI:
        return False
    if not profile.mail_from or not profile.mail_password or not (profile.mail_recipients or []):
        return False
    return send_sale_notice(db, tenant, order, profile=profile)


def try_ai_notice(db: Session, tenant: Tenant, order: Order) -> None:
    """El pedido ya quedó guardado. Si el correo falla, la venta no se deshace."""
    try:
        maybe_send_sale_notice(db, tenant, order)
    except MailError:
        log.info("El aviso de venta no salió order=%s", order.id)
    except Exception:
        log.exception("No se pudo avisar la venta por correo order=%s", order.id)


def send_sale_notice(
    db: Session,
    tenant: Tenant,
    order: Order,
    *,
    profile: TenantProfile | None = None,
) -> bool:
    if order.status not in (STATUS_READY, STATUS_DISPATCHED):
        raise MailError("El correo sale cuando la venta ya está cerrada.")
    if order.mail_notice_sent_at is not None:
        raise MailError("Ese aviso ya se envió.")
    profile = profile or get_or_create_tenant_profile(db, tenant.id)
    recipients = _ready_recipients(profile)
    subject, body = sale_notice_text(tenant, order)
    try:
        deliver(profile, recipients, subject, body)
    except MailError as exc:
        profile.mail_last_error = str(exc)[:240]
        db.flush()
        raise
    order.mail_notice_sent_at = datetime.now(timezone.utc)
    profile.mail_last_error = None
    db.flush()
    return True


def sale_notice_text(tenant: Tenant, order: Order) -> tuple[str, str]:
    who = (order.customer or order.contact_name or order.contact_phone or "Cliente").strip()
    subject = f"Venta cerrada: {who}"
    if order.payment_proof:
        lead = "Este cliente ya pagó por WhatsApp. No le cobren otra vez."
    elif is_cash_on_delivery(order.payment):
        lead = "La venta quedó cerrada contraentrega. El cobro es al entregar."
    else:
        lead = "La venta quedó cerrada. Revisa el pago antes de volver a cobrar."
    lines = [
        lead,
        "",
        f"Negocio: {tenant.business_name or 'Tu negocio'}",
        f"Cliente: {who}",
    ]
    if order.contact_phone:
        lines.append(f"WhatsApp: {order.contact_phone}")
    if order.items:
        lines.append(f"Pedido: {order.items}")
    if order.total:
        lines.append(f"Total: {order.total}")
    if order.payment:
        lines.append(f"Pago: {order.payment}")
    if order.delivery:
        lines.append(f"Entrega: {order.delivery}")
    if order.payment_proof:
        lines.append("Llegó un comprobante. Todavía no está verificado.")
    lines.extend(["", "Este aviso salió del buzón de la empresa."])
    return subject, "\n".join(lines)


def deliver(profile: TenantProfile, recipients: list[str], subject: str, body: str) -> None:
    if not profile.mail_from or not profile.mail_password or not profile.mail_host:
        raise MailError("Primero conecta el correo de la empresa.")
    password = decrypt(profile.mail_password)
    if not password:
        raise MailError("Vuelve a conectar el correo de la empresa.")
    message = EmailMessage()
    message["From"] = formataddr((profile.mail_from, profile.mail_from))
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message.set_content(body)
    try:
        _send(profile.mail_host, int(profile.mail_port or 587), profile.mail_username or profile.mail_from, password, message)
    except MailError:
        raise
    except Exception:
        log.exception("No se pudo enviar el correo de la empresa host=%s", profile.mail_host)
        raise MailError(SEND_ERROR) from None


def _ready_recipients(profile: TenantProfile) -> list[str]:
    if not profile.mail_from or not profile.mail_password:
        raise MailError("Primero conecta el correo de la empresa.")
    recipients = _clean_recipients(list(profile.mail_recipients or []))
    if not recipients:
        raise MailError("Escribe a qué correos del equipo llega el aviso.")
    return recipients


def _clean_recipients(values: list[str]) -> list[str]:
    seen: list[str] = []
    for raw in values:
        for part in re.split(r"[,;\n]+", raw or ""):
            email = part.strip().lower()
            if not email:
                continue
            if not _EMAIL_RE.match(email) or len(email) > 180:
                raise MailError("Hay un correo del equipo que no es válido.")
            if email not in seen:
                seen.append(email)
    if len(seen) > MAX_RECIPIENTS:
        raise MailError("Puedes poner hasta 5 correos del equipo.")
    return seen


def _clean_email(value: str, message: str) -> str:
    email = (value or "").strip().lower()
    if not _EMAIL_RE.match(email) or len(email) > 180:
        raise MailError(message)
    return email


def _clean_host(value: str) -> str:
    host = (value or "").strip().lower().rstrip(".")
    if not _HOST_RE.match(host) or len(host) > 180:
        raise MailError("Escribe el servidor de correo, por ejemplo smtp.tuempresa.com.")
    return host


def _assert_public_host(host: str) -> None:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise MailError("No encontramos ese servidor de correo.") from exc
    if not infos:
        raise MailError("No encontramos ese servidor de correo.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise MailError("Ese servidor de correo no se puede usar.")


def _probe(host: str, port: int, username: str, password: str) -> None:
    try:
        client = _open(host, port)
        try:
            client.login(username, password)
        finally:
            client.quit()
    except MailError:
        raise
    except Exception:
        log.exception("No se pudo entrar al correo de la empresa host=%s", host)
        raise MailError(LOGIN_ERROR) from None


def _send(host: str, port: int, username: str, password: str, message: EmailMessage) -> None:
    client = _open(host, port)
    try:
        client.login(username, password)
        client.send_message(message)
    finally:
        try:
            client.quit()
        except Exception:
            client.close()


def _open(host: str, port: int) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if port == 465:
        client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
    else:
        client = smtplib.SMTP(host, port, timeout=15)
        client.ehlo()
        client.starttls(context=context)
        client.ehlo()
    return client
