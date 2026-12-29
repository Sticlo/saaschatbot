from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.shared.core.auth_cookies import clear_auth_cookie, set_auth_cookie

from app.shared.core.deps import RequireViewer
from app.shared.core.security import burn_password_check_time, hash_password, verify_password
from app.shared.core.sessions import (
    SessionInvalid,
    issue_token,
    resolve_session,
    revoke_all_sessions,
    revoke_token,
)
from app.infrastructure.persistence.database import get_db
from app.domain.entities import Tenant, User
from app.infrastructure.cache.redis_client import cache_set, tenant_cache_key
from app.presentation.schemas.auth import (
    EmailLookupRequest,
    EmailLookupResponse,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    MagicLinkRequest,
    MagicLinkResponse,
    MagicLinkVerifyRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserResponse,
)
from app.application.auth.password_reset_service import (
    create_password_reset_token,
    reset_password_with_token,
)
from app.application.auth.oauth_service import (
    consume_oauth_finish_token,
    consume_oauth_state,
    create_oauth_finish_token,
    create_oauth_state,
    fetch_github_profile,
    fetch_google_profile,
    github_authorize_url,
    google_authorize_url,
    oauth_provider_enabled,
    pop_oauth_attribution,
    resolve_oauth_user,
)
from app.application.integration.siochat import ATTRIBUTION_KEYS
from app.presentation.schemas.plans import ChangePasswordRequest
from app.application.billing.tenant_service import log_audit, register_tenant_with_owner
from app.application.auth.legal_consent_service import LEGAL_REQUIRED_MESSAGE, record_legal_consent
from app.application.auth.magic_link_service import consume_magic_link, create_magic_link
from app.application.billing.subscription_service import get_tenant_subscription
from app.config import settings
from app.domain.entities.enums import SubscriptionStatus
from app.shared.core.rate_limit import (
    client_ip,
    enforce_rate_limit,
    rate_limit_exceeded,
    rate_limit_record,
)
from app.shared.core.auth_cookies import AUTH_COOKIE_NAME

router = APIRouter(prefix="/auth", tags=["auth"])
log = logging.getLogger(__name__)

_FORGOT_PASSWORD_MESSAGE = (
    "Si el correo tiene una cuenta con contraseña, te enviamos un enlace para restablecerla."
)


def _client_ip(request: Request) -> str:
    return client_ip(request)


def _auth_json_response(token_body: TokenResponse, *, status_code: int = 200) -> JSONResponse:
    response = JSONResponse(content=token_body.model_dump(mode="json"), status_code=status_code)
    set_auth_cookie(response, token_body.access_token)
    return response


def _token_for_user(user: User) -> TokenResponse:
    token = issue_token(user)
    return TokenResponse(
        access_token=token,
        user_id=user.id,
        tenant_id=user.tenant_id,
        role=user.role,
        email=user.email,
    )


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(
    body: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    if not body.accept_legal:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=LEGAL_REQUIRED_MESSAGE)
    enforce_rate_limit(f"register:ip:{_client_ip(request)}", limit=10, window_seconds=3600)
    try:
        pwd_hash = hash_password(body.password, email=body.email)
        tenant, owner = register_tenant_with_owner(
            db,
            business_name=body.business_name.strip(),
            owner_name=body.owner_name.strip(),
            email=body.email.lower().strip(),
            hashed_password=pwd_hash,
            attribution=body.attribution.model_dump() if body.attribution else None,
        )
        owner.last_login_at = datetime.now(timezone.utc)
        record_legal_consent(
            db,
            tenant_id=tenant.id,
            user_id=owner.id,
            email=owner.email,
            method="registro_contrasena",
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent"),
            marketing_opt_in=body.accept_marketing,
        )
        log_audit(
            db,
            tenant_id=tenant.id,
            user_id=owner.id,
            action="tenant.registered",
            details={"business_name": tenant.business_name, "slug": tenant.slug},
            ip_address=_client_ip(request),
        )
        db.commit()
        db.refresh(owner)

        cache_set(
            tenant_cache_key(str(tenant.id), "plan"),
            tenant.plan,
            ttl_seconds=900,
        )
        return _auth_json_response(_token_for_user(owner), status_code=status.HTTP_201_CREATED)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El email ya está registrado en este tenant o slug duplicado",
        ) from exc
    except RuntimeError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@router.post("/lookup-email", response_model=EmailLookupResponse)
def lookup_email(body: EmailLookupRequest, request: Request, db: Session = Depends(get_db)):
    # Revela si un correo tiene cuenta (lo necesita el login): límite estricto contra enumeración.
    enforce_rate_limit(f"lookup:ip:{_client_ip(request)}", limit=30, window_seconds=600)
    email = body.email.lower().strip()
    exists = (
        db.query(User.id)
        .filter(User.email == email, User.is_active.is_(True))
        .first()
        is not None
    )
    return EmailLookupResponse(email=email, exists=exists)


@router.post("/forgot-password", response_model=ForgotPasswordResponse)
def forgot_password(body: ForgotPasswordRequest, request: Request, db: Session = Depends(get_db)):
    email = body.email.lower().strip()
    ip = _client_ip(request)

    if rate_limit_exceeded(
        f"forgot:email:{email}",
        limit=settings.auth_forgot_max_attempts,
    ) or rate_limit_exceeded(
        f"forgot:ip:{ip}",
        limit=settings.auth_forgot_max_attempts * 3,
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos. Espera unos minutos e intenta de nuevo.",
        )

    rate_limit_record(f"forgot:email:{email}", window_seconds=settings.auth_forgot_window_seconds)
    rate_limit_record(f"forgot:ip:{ip}", window_seconds=settings.auth_forgot_window_seconds)

    dev_link: Optional[str] = None
    user = db.query(User).filter(User.email == email, User.is_active.is_(True)).first()
    if user and user.hashed_password:
        try:
            _, dev_link = create_password_reset_token(
                email=email,
                user_id=str(user.id),
            )
        except RuntimeError as exc:
            log.exception("Forgot password email failed")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc

    return ForgotPasswordResponse(message=_FORGOT_PASSWORD_MESSAGE, dev_link=dev_link)


@router.post("/reset-password", response_model=TokenResponse)
def reset_password(body: ResetPasswordRequest, request: Request, db: Session = Depends(get_db)):
    ip = _client_ip(request)
    if rate_limit_exceeded(f"reset:ip:{ip}", limit=20):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos. Espera unos minutos e intenta de nuevo.",
        )
    rate_limit_record(f"reset:ip:{ip}", window_seconds=3600)

    try:
        user = reset_password_with_token(
            db,
            body.token.strip(),
            body.password,
            ip_address=ip,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)

    tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).first()
    if tenant:
        cache_set(tenant_cache_key(str(tenant.id), "plan"), tenant.plan, ttl_seconds=900)

    return _auth_json_response(_token_for_user(user))


@router.get("/providers")
def auth_providers():
    return {
        "google": oauth_provider_enabled("google"),
        "github": oauth_provider_enabled("github"),
    }


def _is_safe_next_path(path: str) -> bool:
    cleaned = (path or "").strip()
    # Los navegadores leen «/\evil.com» como «//evil.com»: solo rutas internas sin trucos.
    if "\\" in cleaned or any(ord(ch) < 32 for ch in cleaned):
        return False
    return cleaned.startswith("/") and not cleaned.startswith("//")


def _site_url(path: str) -> str:
    site = settings.site_public_url.rstrip("/")
    api = settings.app_public_url.rstrip("/")
    panel = settings.panel_base_url()
    if path.startswith("http://") or path.startswith("https://"):
        if path.startswith(site) or path.startswith(api) or path.startswith(panel):
            return path
        return site
    if path.startswith("/api/"):
        return f"{api}{path}"
    if path.startswith("/panel"):
        return f"{panel}{path}"
    return f"{site}{path}"


def _resolve_oauth_redirect(user: User, db: Session, next_url: Optional[str]) -> str:
    if next_url and _is_safe_next_path(next_url):
        return _site_url(next_url)

    subscription = get_tenant_subscription(db, user.tenant_id)
    if subscription and subscription.status == SubscriptionStatus.TRIAL.value:
        return _site_url("/panel?welcome=1")

    return settings.oauth_success_redirect


def _oauth_error_redirect(message: str) -> RedirectResponse:
    from urllib.parse import quote

    base = settings.oauth_error_redirect.rstrip("/")
    return RedirectResponse(f"{base}?error={quote(message)}")


def _with_oauth_flag(url: str) -> str:
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}oauth=1"


def _to_site_relative(url: str) -> str:
    for base in (settings.panel_base_url(), settings.site_public_url.rstrip("/")):
        if url.startswith(base):
            suffix = url[len(base):]
            return suffix or "/"
    if _is_safe_next_path(url):
        return url
    return "/precios"


def _oauth_finish_url(access_token: str, destination: str) -> str:
    from urllib.parse import urlencode

    finish_token = create_oauth_finish_token(access_token)
    # La cookie debe quedar en el dominio del panel/API, que es quien la lee.
    panel = settings.panel_base_url()
    params = urlencode({"token": finish_token, "next": _to_site_relative(destination)})
    return f"{panel}/api/v1/auth/oauth/finish?{params}"


def _oauth_success_redirect(user: User, db: Session, next_url: Optional[str] = None) -> RedirectResponse:
    access_token = issue_token(user)
    destination = _resolve_oauth_redirect(user, db, next_url)
    return RedirectResponse(_oauth_finish_url(access_token, destination))


@router.get("/oauth/finish")
def oauth_finish(
    token: str = Query(..., min_length=16),
    next: Optional[str] = Query(default=None),
):
    """Sets session cookie on the site origin after OAuth callback on the API port."""
    access_token = consume_oauth_finish_token(token.strip())
    if not access_token:
        return _oauth_error_redirect("Enlace de inicio expirado. Intenta de nuevo.")

    if next and _is_safe_next_path(next):
        target = _with_oauth_flag(_site_url(next))
    else:
        target = _with_oauth_flag(settings.oauth_success_redirect)

    response = RedirectResponse(target)
    set_auth_cookie(response, access_token)
    return response


def _attribution_from_query(request: Request) -> Optional[dict[str, str]]:
    found = {
        key: request.query_params[key][:200]
        for key in (*ATTRIBUTION_KEYS, "lead")
        if request.query_params.get(key)
    }
    return found or None


@router.get("/google/start")
def google_oauth_start(request: Request, next: Optional[str] = Query(default=None)):
    enforce_rate_limit(f"oauth:ip:{_client_ip(request)}", limit=30, window_seconds=600)
    if not oauth_provider_enabled("google"):
        return _oauth_error_redirect(
            "Google no está configurado. Añade GOOGLE_CLIENT_ID al .env del backend."
        )
    state = create_oauth_state("google", next, _attribution_from_query(request))
    return RedirectResponse(google_authorize_url(state))


@router.get("/google/callback")
def google_oauth_callback(
    request: Request,
    db: Session = Depends(get_db),
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
):
    if state and state.startswith("gcal_"):
        return _finish_calendar_oauth(db, code=code, state=state, error=error)
    if state and state.startswith("gsheet_"):
        return _finish_sheets_oauth(db, code=code, state=state, error=error)
    if error:
        return _oauth_error_redirect("Cancelaste el inicio con Google")
    attribution = pop_oauth_attribution(state or "")
    state_ok, next_url = consume_oauth_state(state or "", "google")
    if not code or not state_ok:
        return _oauth_error_redirect("Enlace de Google inválido o expirado")
    try:
        profile = fetch_google_profile(code)
        user = resolve_oauth_user(
            db,
            profile,
            ip_address=_client_ip(request),
            attribution=attribution,
        )
        user.last_login_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(user)
        return _oauth_success_redirect(user, db, next_url)
    except ValueError as exc:
        db.rollback()
        return _oauth_error_redirect(str(exc))
    except Exception:
        db.rollback()
        log.exception("Google OAuth callback failed")
        return _oauth_error_redirect("No pudimos entrar con Google")


def _finish_calendar_oauth(
    db: Session,
    *,
    code: Optional[str],
    state: str,
    error: Optional[str],
) -> RedirectResponse:
    from urllib.parse import quote
    from uuid import UUID

    from app.application.appointments.google_calendar_service import (
        CalendarError,
        finish_calendar_connect,
        pop_calendar_state,
    )

    panel = settings.panel_base_url().rstrip("/") + "/panel"
    pending = pop_calendar_state(state)
    if error or not code or pending is None:
        message = "Cancelaste la conexión del calendario" if error else "El enlace del calendario venció. Vuelve a conectarlo."
        return RedirectResponse(f"{panel}?calendar=error&msg={quote(message)}")
    tenant_id, _user_id = pending
    from app.application.billing.plan_service import GOOGLE_PLAN_MESSAGE, google_calendar_allowed

    tenant = db.get(Tenant, UUID(tenant_id))
    if not google_calendar_allowed(db, tenant):
        return RedirectResponse(f"{panel}?calendar=error&msg={quote(GOOGLE_PLAN_MESSAGE)}")
    try:
        finish_calendar_connect(db, tenant_id=UUID(tenant_id), code=code)
        db.commit()
    except (CalendarError, ValueError) as exc:
        db.rollback()
        return RedirectResponse(f"{panel}?calendar=error&msg={quote(str(exc))}")
    except Exception:
        db.rollback()
        log.exception("Google Calendar connect failed")
        return RedirectResponse(f"{panel}?calendar=error&msg={quote('No pudimos conectar el calendario')}")
    return RedirectResponse(f"{panel}?calendar=ok")


def _finish_sheets_oauth(
    db: Session,
    *,
    code: Optional[str],
    state: str,
    error: Optional[str],
) -> RedirectResponse:
    from urllib.parse import quote
    from uuid import UUID

    from app.application.integrations.google_sheets_service import (
        SheetsError,
        finish_sheets_connect,
        pop_sheets_state,
    )

    panel = settings.panel_base_url().rstrip("/") + "/panel"
    pending = pop_sheets_state(state)
    if error or not code or pending is None:
        message = "Cancelaste la conexión de la hoja" if error else "El enlace de la hoja venció. Vuelve a conectarla."
        return RedirectResponse(f"{panel}?sheets=error&msg={quote(message)}")
    tenant_id, _user_id = pending
    try:
        finish_sheets_connect(db, tenant_id=UUID(tenant_id), code=code)
        db.commit()
    except (SheetsError, ValueError) as exc:
        db.rollback()
        return RedirectResponse(f"{panel}?sheets=error&msg={quote(str(exc))}")
    except Exception:
        db.rollback()
        log.exception("Google Sheets connect failed")
        return RedirectResponse(f"{panel}?sheets=error&msg={quote('No pudimos conectar la hoja de Google')}")
    return RedirectResponse(f"{panel}?sheets=ok")


@router.get("/github/start")
def github_oauth_start(request: Request, next: Optional[str] = Query(default=None)):
    enforce_rate_limit(f"oauth:ip:{_client_ip(request)}", limit=30, window_seconds=600)
    if not oauth_provider_enabled("github"):
        return _oauth_error_redirect(
            "GitHub no está configurado. Añade GITHUB_CLIENT_ID al .env del backend."
        )
    state = create_oauth_state("github", next, _attribution_from_query(request))
    return RedirectResponse(github_authorize_url(state))


@router.get("/github/callback")
def github_oauth_callback(
    request: Request,
    db: Session = Depends(get_db),
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
):
    if error:
        return _oauth_error_redirect("Cancelaste el inicio con GitHub")
    attribution = pop_oauth_attribution(state or "")
    state_ok, next_url = consume_oauth_state(state or "", "github")
    if not code or not state_ok:
        return _oauth_error_redirect("Enlace de GitHub inválido o expirado")
    try:
        profile = fetch_github_profile(code)
        user = resolve_oauth_user(
            db,
            profile,
            ip_address=_client_ip(request),
            attribution=attribution,
        )
        user.last_login_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(user)
        return _oauth_success_redirect(user, db, next_url)
    except ValueError as exc:
        db.rollback()
        return _oauth_error_redirect(str(exc))
    except Exception:
        db.rollback()
        log.exception("GitHub OAuth callback failed")
        return _oauth_error_redirect("No pudimos entrar con GitHub")


@router.post("/magic-link", response_model=MagicLinkResponse)
def request_magic_link(body: MagicLinkRequest, request: Request, db: Session = Depends(get_db)):
    email = body.email.lower().strip()
    # Cada enlace es un correo enviado: frena el spam a terceros y el gasto en el proveedor.
    enforce_rate_limit(f"magic:email:{email}", limit=5, window_seconds=900)
    enforce_rate_limit(f"magic:ip:{_client_ip(request)}", limit=20, window_seconds=3600)
    user = (
        db.query(User.id)
        .filter(User.email == email, User.is_active.is_(True))
        .first()
    )

    if user is None:
        business_name = (body.business_name or "").strip()
        owner_name = (body.owner_name or "").strip()
        if len(business_name) < 2 or len(owner_name) < 2:
            return MagicLinkResponse(
                sent=False,
                needs_signup=True,
                message="Completa los datos de tu negocio para crear la cuenta.",
            )
        if not body.accept_legal:
            return MagicLinkResponse(sent=False, needs_signup=True, message=LEGAL_REQUIRED_MESSAGE)
        _, dev_link = create_magic_link(
            email=email,
            kind="register",
            business_name=business_name,
            owner_name=owner_name,
            consent={
                "marketing": body.accept_marketing,
                "ip": _client_ip(request),
                "user_agent": request.headers.get("user-agent") or "",
            },
            attribution=body.attribution.model_dump() if body.attribution else None,
        )
        return MagicLinkResponse(
            sent=True,
            message="Te enviamos un enlace para crear tu cuenta.",
            dev_link=dev_link,
        )

    _, dev_link = create_magic_link(email=email, kind="login")
    return MagicLinkResponse(
        sent=True,
        message="Te enviamos un enlace para entrar.",
        dev_link=dev_link,
    )


@router.post("/magic-link/verify", response_model=TokenResponse)
def verify_magic_link(body: MagicLinkVerifyRequest, request: Request, db: Session = Depends(get_db)):
    enforce_rate_limit(f"magic-verify:ip:{_client_ip(request)}", limit=30, window_seconds=900)
    try:
        user = consume_magic_link(
            db,
            body.token.strip(),
            ip_address=_client_ip(request),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    user.last_login_at = datetime.now(timezone.utc)
    db.commit()

    tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).first()
    if tenant:
        cache_set(tenant_cache_key(str(tenant.id), "plan"), tenant.plan, ttl_seconds=900)

    return _auth_json_response(_token_for_user(user))


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)):
    email = body.email.lower().strip()
    ip = _client_ip(request)
    rate_key = f"login:{email}:{ip}"

    # Por correo+IP (usuario que se equivoca), por correo (ataque distribuido a una cuenta) y
    # por IP (una IP probando muchas cuentas).
    window = settings.auth_login_window_seconds
    if (
        rate_limit_exceeded(rate_key, limit=settings.auth_login_max_attempts)
        or rate_limit_exceeded(f"login:email:{email}", limit=settings.auth_login_max_attempts * 3)
        or rate_limit_exceeded(f"login:ip:{ip}", limit=settings.auth_login_max_attempts * 5)
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos. Espera unos minutos e intenta de nuevo.",
            headers={"Retry-After": str(window)},
        )

    def record_failure() -> None:
        rate_limit_record(rate_key, window_seconds=window)
        rate_limit_record(f"login:email:{email}", window_seconds=window)
        rate_limit_record(f"login:ip:{ip}", window_seconds=window)

    user = db.query(User).filter(User.email == email, User.is_active.is_(True)).first()
    if user is None:
        burn_password_check_time(body.password)
        record_failure()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email o contraseña incorrectos",
        )
    if not user.hashed_password:
        provider = (user.oauth_provider or "Google/GitHub").title()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Esta cuenta usa {provider}. Entra con ese botón.",
        )
    if not verify_password(body.password, user.hashed_password):
        record_failure()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email o contraseña incorrectos",
        )

    tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id, Tenant.is_active.is_(True)).first()
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cuenta de negocio inactiva",
        )

    user.last_login_at = datetime.now(timezone.utc)
    log_audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        action="user.login",
        ip_address=_client_ip(request),
    )
    db.commit()

    cache_set(tenant_cache_key(str(tenant.id), "plan"), tenant.plan, ttl_seconds=900)
    return _auth_json_response(_token_for_user(user))


def _presented_token(request: Request) -> str:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.cookies.get(AUTH_COOKIE_NAME) or "").strip()


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> None:
    """Cierra esta sesión: el token queda revocado aunque alguien lo hubiera copiado."""
    token = _presented_token(request)
    if token:
        try:
            revoke_token(resolve_session(db, token).payload)
        except SessionInvalid:
            pass
    clear_auth_cookie(response)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(request: Request, response: Response, current: RequireViewer, db: Session = Depends(get_db)) -> None:
    """Cierra la sesión en todos los dispositivos (p. ej. si perdiste el celular)."""
    user = db.query(User).filter(User.id == current.id).first()
    if user is not None:
        revoke_all_sessions(user)
        log_audit(
            db,
            tenant_id=current.tenant_id,
            user_id=current.id,
            action="user.logout_all",
            ip_address=_client_ip(request),
        )
        db.commit()
    request.state.renewed_token = None
    clear_auth_cookie(response)


@router.get("/me", response_model=UserResponse)
def me(current: RequireViewer):
    return current.user


@router.patch("/me/password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    body: ChangePasswordRequest,
    request: Request,
    response: Response,
    current: RequireViewer,
    db: Session = Depends(get_db),
):
    enforce_rate_limit(f"change-password:user:{current.id}", limit=10, window_seconds=3600)
    user = db.query(User).filter(User.id == current.id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    if not user.hashed_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tu cuenta usa Google o GitHub. No tiene contraseña local.",
        )
    if not verify_password(body.current_password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Contraseña actual incorrecta",
        )
    if body.current_password == body.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La nueva contraseña debe ser diferente",
        )

    try:
        user.hashed_password = hash_password(body.new_password, email=user.email)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="user.password_changed",
        ip_address=_client_ip(request),
    )
    # Cualquier otra sesión (posible intruso) queda fuera; este dispositivo sigue dentro.
    revoke_all_sessions(user)
    db.commit()
    db.refresh(user)
    request.state.renewed_token = None
    set_auth_cookie(response, issue_token(user))

