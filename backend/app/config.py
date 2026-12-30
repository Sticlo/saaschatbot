from __future__ import annotations

from pathlib import Path

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ALLOWED_DEEPSEEK_MODEL = "deepseek-flash"
_INSECURE_SECRET_KEYS = frozenset(
    {"change-me-in-env", "change-me", "secret", "changeme", ""}
)
_INSECURE_WEBHOOK_SECRETS = frozenset(
    {"change-me-webhook-secret", "dev-webhook-secret-local", ""}
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "SaasChatbot"
    app_env: str = "development"
    debug: bool = True
    secret_key: str = "change-me-in-env"

    api_host: str = "0.0.0.0"
    api_port: int = 8000

    database_url: str = "postgresql+psycopg://saaschatbot:password@localhost:5432/saaschatbot"
    redis_url: str = "redis://localhost:6379/0"
    # Conexiones por proceso. Presupuesto: (procesos API + workers) × (pool + overflow)
    # debe quedar bajo max_connections de Postgres (100 por defecto).
    db_pool_size: int = 5
    db_max_overflow: int = 5

    jwt_algorithm: str = "HS256"
    # 7 días; con uso activo la cookie se renueva sola (session_refresh_after_minutes).
    jwt_access_token_expire_minutes: int = 10080
    session_refresh_after_minutes: int = 1440

    # Anti-abuso. Límites por IP en ventana de 1 minuto (Redis); si Redis cae no bloquean.
    rate_limit_enabled: bool = True
    rate_limit_api_per_minute: int = 300
    rate_limit_auth_per_minute: int = 30
    rate_limit_webhook_per_minute: int = 600
    rate_limit_billing_per_hour: int = 12
    # Detrás de Cloudflare (proxy naranja): usar CF-Connecting-IP como IP real. Solo activar
    # si el origen acepta tráfico únicamente de Cloudflare; si no, la IP se puede falsificar.
    trust_cloudflare_ip: bool = False
    max_request_body_bytes: int = 1_048_576
    # Catálogos en PDF de hasta 10 MB + el sobre del multipart.
    max_upload_body_bytes: int = 11 * 1_048_576
    max_webhook_body_bytes: int = 40 * 1_048_576
    # Token para ver /health detallado desde fuera (monitoreo). Vacío = solo red interna.
    health_token: str = ""
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = 0.0
    # Alertas al desarrollador (Telegram y/o correo). Vacíos = solo quedan en el log.
    ops_alerts_enabled: bool = True
    # Correos (separados por coma) que entran a la consola de plataforma en /panel/admin.
    platform_admin_emails: str = ""
    ops_alert_email: str = ""
    ops_telegram_bot_token: str = ""
    ops_telegram_chat_id: str = ""
    # Mismo problema repetido: un aviso cada tantos segundos con el conteo acumulado.
    ops_alert_throttle_seconds: int = 900
    ops_ai_queue_alert_threshold: int = 150
    ops_webhook_queue_alert_threshold: int = 500
    # Carpeta de respaldos montada en la API (solo lectura); vacío = no se vigila.
    backup_status_dir: str = "/backups"

    # siochat (prospección): consulta el estado de cada lead y recibe eventos firmados.
    integration_api_token: str = ""
    integration_webhook_url: str = ""
    omitel_webhook_secret: str = ""

    trial_bait_limit: int = 10
    # Prueba gratis desde el registro; al vencer la IA deja de responder hasta que paguen.
    trial_days: int = 3
    paid_daily_bait_limit: int = 100
    default_plan_slug: str = "basico"

    # DeepSeek IA — solo deepseek-flash sin thinking (económico). No usar v4-pro.
    deepseek_api_key: str = ""
    deepseek_api_base: str = "https://api.deepseek.com"
    deepseek_chat_model: str = ALLOWED_DEEPSEEK_MODEL
    deepseek_classifier_model: str = ALLOWED_DEEPSEEK_MODEL
    # Gemini — entiende notas de voz e imágenes (DeepSeek solo recibe texto).
    gemini_api_key: str = ""
    gemini_api_base: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_audio_model: str = "gemini-3.5-flash-lite"
    gemini_image_model: str = "gemini-3.5-flash-lite"
    # Respaldo de texto cuando DeepSeek no responde.
    gemini_text_model: str = "gemini-3.5-flash-lite"
    ai_provider_timeout_seconds: float = 25.0
    ai_audio_max_mb: float = 15.0
    ai_image_max_mb: float = 10.0
    # La gente escribe en varios mensajes seguidos («hola» / «una pregunta» / «cuánto vale…»):
    # la IA espera a que el cliente haga una pausa y contesta todo junto, como una persona.
    # Más pausa = menos respuestas en ráfaga (señal típica de ban en WhatsApp no oficial).
    ai_burst_quiet_seconds: float = 6.0
    # Tope desde el primer mensaje de la ráfaga: si sigue escribiendo, igual le respondemos.
    ai_burst_max_wait_seconds: float = 30.0
    # Costo IA — deepseek-flash + heurísticas (sin clasificador LLM por defecto)
    ai_classifier_use_llm: bool = False
    ai_history_messages: int = 10
    ai_reply_max_tokens: int = 350
    ai_trial_daily_reply_limit: int = 80
    ai_paid_daily_reply_limit: int = 1_600
    ai_default_mode: str = "qualify"
    ai_trial_daily_classify_limit: int = 500
    ai_paid_daily_classify_limit: int = 0  # 0 = ilimitado (clasificar no cuesta casi nada)
    ai_classify_delay_seconds: float = 0.3
    # «Escribiendo…» antes de cada mensaje de la IA, según su largo. 0 = sin espera.
    ai_typing_max_ms: int = 4000
    # «Escribiendo…» desde que la IA empieza a pensar la respuesta (tope por si nunca llega). 0 = apagado.
    ai_thinking_typing_ms: int = 15000
    # Cuidar el número: la IA marca leído antes de responder, no pasa de N envíos por minuto
    # (los demás esperan en cola) y parte en varios mensajes lo que pase de este largo.
    # 5/min sigue siendo conservador; 3/min en hoteles con varios chats a la vez se siente eterno.
    ai_mark_read_before_reply: bool = True
    ai_max_sends_per_minute: int = 5
    ai_send_queue_max_wait_seconds: int = 90
    # Pico viral (p. ej. video): N mensajes entrantes en la ventana → modo calma (menos envíos/min).
    viral_inbound_window_seconds: int = 600
    viral_inbound_threshold: int = 40
    viral_calm_seconds: int = 7200
    viral_max_sends_per_minute: int = 2
    # Pausa entre fotos/PDF del bot (ms). 0 = sin hueco extra (sigue el tope por minuto).
    ai_media_gap_ms: int = 3500
    # «Muéstrame todo»: máximo de productos con foto por respuesta (2 × 1 foto = 2 imágenes).
    ai_max_products_per_photo_reply: int = 2
    # Fotos por producto en un mismo turno (cada producto puede tener hasta 4 guardadas).
    ai_max_photos_per_product_send: int = 1
    # Seguimientos a quien dejó de responder: escribirle a quien no contesta es lo que más restringe
    # números. Tope diario por negocio y pausa si en 7 días casi nadie responde.
    whatsapp_official_rules: bool = True
    # Apagado: no salen recordatorios ni avisos al dueño por iniciativa propia.
    whatsapp_proactive_messages: bool = False
    # Seguimiento a quien ya escribió y dejó de contestar, solo dentro de las 24 h y una sola vez.
    # Apagado hasta que se encienda a propósito: en producción escribiría a clientes reales.
    whatsapp_followup_messages: bool = False
    followup_daily_cap: int = 5
    followup_min_reply_rate: float = 0.15
    followup_min_sample: int = 40
    ai_max_message_chars: int = 1000
    ai_maps_plans_per_day: int = 5

    # Workers — en producción la API no arranca workers (procesos separados).
    embed_workers_in_api: bool = False
    ai_max_parallel_jobs: int = 20
    ai_slot_wait_seconds: float = 120.0
    # Respuestas IA simultáneas por proceso worker (cada una espera a DeepSeek varios segundos).
    ai_worker_threads: int = 8
    # Un negocio con mucho tráfico no puede ocupar todos los slots globales.
    ai_max_parallel_per_tenant: int = 3
    # Tras una caída, la IA no contesta mensajes más viejos que esto (el dueño los ve en el panel).
    ai_max_reply_age_minutes: int = 120

    # Réplicas sugeridas en docker-compose.prod (documentación operativa).
    worker_webhook_replicas: int = 5
    worker_outbound_replicas: int = 15
    worker_ai_replicas: int = 4

    evolution_api_url: str = "http://localhost:8080"
    evolution_api_key: str = "change-me-evolution-key"
    evolution_database_url: str = ""
    app_public_url: str = "http://localhost:8000"
    evolution_webhook_secret: str = "change-me-webhook-secret"
    # Cada negocio recibe su propia clave derivada; aceptar la global solo durante una migración.
    evolution_webhook_accept_legacy_secret: bool = False
    # True solo si Evolution corre dentro de Docker y la API en el host (localhost).
    evolution_in_docker: bool = False

    # Tras escanear QR: solo mensajes nuevos (webhooks), sin importar chats antiguos.
    whatsapp_import_history_on_connect: bool = False

    # WhatsApp provider: waha (Chrome real, recomendado) | evolution
    # Por tenant puede forzarse Meta Cloud API (whatsapp_sessions.provider=meta).
    whatsapp_provider: str = "evolution"
    waha_api_url: str = "http://localhost:3001"
    waha_api_key: str = "dev-waha-key-local"
    waha_engine: str = "WEBJS"

    # Meta WhatsApp Cloud API (oficial). Token/phone_number_id también van por sesión.
    meta_graph_api_version: str = "v21.0"
    meta_graph_api_base: str = "https://graph.facebook.com"
    # App-level: verificación del webhook GET hub.challenge
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_webhook_verify_token: str = ""
    # Token de sistema opcional (fallback si la sesión no trae el suyo)
    meta_system_user_token: str = ""
    # Piloto: permite meta/connect sin feature official_whatsapp_api (Blindado).
    meta_pilot_bypass_plan: bool = False
    # Embedded Signup (Tech Provider). Vacío = botón oculto y endpoint deshabilitado.
    meta_embedded_signup_config_id: str = ""
    # whatsapp_business_app_onboarding = coexistencia (el cliente conserva la app de WhatsApp Business).
    meta_embedded_signup_feature_type: str = "whatsapp_business_app_onboarding"
    # Con el registro oficial activo, solo estos correos siguen viendo el QR.
    legacy_qr_emails: str = (
        "bajoelcieloglamping@gmail.com,hotelcannesmedellin@gmail.com,"
        "rineventos@gmail.com"
    )

    # Chatwoot — sincronización WhatsApp vía WAHA/Evolution ↔ Chatwoot ↔ panel
    chatwoot_enabled: bool = True
    chatwoot_url: str = "http://localhost:3000"
    chatwoot_account_id: str = "1"
    chatwoot_api_token: str = ""
    chatwoot_days_limit_import_messages: int = 3
    chatwoot_inbox_messages_per_chat: int = 15
    chatwoot_inbox_max_chats_per_sync: int = 12
    chatwoot_webhook_secret: str = "dev-chatwoot-webhook-local"

    # OAuth — Google / GitHub (login social)
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/api/v1/auth/google/callback"
    github_client_id: str = ""
    github_client_secret: str = ""
    github_redirect_uri: str = "http://localhost:8000/api/v1/auth/github/callback"
    oauth_success_redirect: str = "http://localhost:4200/precios"
    oauth_error_redirect: str = "http://localhost:4200/login"
    resend_api_key: str = ""
    email_from: str = "Omitel <onboarding@resend.dev>"
    site_public_url: str = "http://localhost:4200"
    # Dominio donde viven el panel y la API (p. ej. https://app.omitel.net). Vacío = mismo
    # origen que el sitio (dev con proxy de Angular). Ahí queda la cookie de sesión.
    panel_public_url: str = ""
    # Orígenes extra para CORS separados por coma (el de site_public_url ya se incluye).
    cors_origins: str = ""
    # URL por la que Evolution llega a la API dentro de la red interna (p. ej. http://api:8000).
    evolution_webhook_internal_url: str = ""
    # Días de gracia tras vencer el periodo pagado antes de pasar a «pago pendiente».
    subscription_grace_days: int = 3
    magic_link_expire_minutes: int = 15
    password_reset_expire_minutes: int = 30
    auth_login_max_attempts: int = 10
    auth_login_window_seconds: int = 900
    auth_forgot_max_attempts: int = 5
    auth_forgot_window_seconds: int = 3600

    # Bold — única pasarela de cobro.
    bold_identity_key: str = ""
    bold_secret_key: str = ""
    # En pruebas la firma del webhook de Bold usa una clave vacía.
    bold_sandbox: bool = False
    # Cobro de prueba: solo este correo paga este valor. El precio público no cambia.
    bold_test_payer_email: str = "kofix459@gmail.com"
    bold_test_amount_cop: int = 1000
    # Fundadores que se quedan en Fundador aunque la consola no se los haya asignado.
    legacy_plan_price_emails: str = (
        "bajoelcieloglamping@gmail.com,hotelcannesmedellin@gmail.com,rineventos@gmail.com,kofix459@gmail.com"
    )

    # Wompi — pagos COP (Colombia)
    wompi_public_key: str = ""
    wompi_private_key: str = ""
    wompi_integrity_secret: str = ""
    wompi_events_secret: str = ""
    wompi_checkout_redirect_url: str = "http://localhost:4200/precios"
    wompi_api_base_url: str = ""

    def chatwoot_base_url(self) -> str:
        """URL que Evolution usa para hablar con Chatwoot."""
        url = self.chatwoot_url.rstrip("/")
        if self.evolution_in_docker:
            return url.replace("://localhost", "://chatwoot").replace("://127.0.0.1", "://chatwoot")
        return url

    def chatwoot_internal_url(self) -> str:
        """URL que WAHA en Docker usa para llegar a Chatwoot."""
        return self.chatwoot_url.rstrip("/").replace("://localhost", "://chatwoot").replace(
            "://127.0.0.1", "://chatwoot"
        )

    def chatwoot_webhook_path_token(self) -> str:
        """Chatwoot no permite cabeceras propias en webhooks: la clave va en la ruta."""
        import hashlib
        import hmac

        return hmac.new(
            self.chatwoot_webhook_secret.encode("utf-8"), b"chatwoot-webhook", hashlib.sha256
        ).hexdigest()

    def chatwoot_webhook_url(self) -> str:
        return f"{self.evolution_webhook_base_url()}/webhooks/chatwoot/{self.chatwoot_webhook_path_token()}"

    def panel_base_url(self) -> str:
        return (self.panel_public_url or self.site_public_url).rstrip("/")

    def cors_allowed_origins(self) -> list[str]:
        origins = [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]
        origins.append(self.site_public_url.rstrip("/"))
        if self.debug:
            origins += [
                "http://localhost:4200",
                "http://127.0.0.1:4200",
                "http://localhost:4300",
                "http://127.0.0.1:4300",
                "http://localhost:4000",
                "http://127.0.0.1:4000",
            ]
        return sorted(set(origins))

    def trusted_origins(self) -> set[str]:
        """Orígenes desde los que un navegador puede hacer peticiones con la cookie de sesión."""
        origins = set(self.cors_allowed_origins())
        for url in (self.app_public_url, self.panel_public_url):
            if url:
                origins.add(url.strip().rstrip("/"))
        return origins

    def platform_admins(self) -> set[str]:
        return {e.strip().lower() for e in self.platform_admin_emails.split(",") if e.strip()}

    def is_production(self) -> bool:
        return (self.app_env or "").lower() in ("production", "prod")

    def trusted_hosts(self) -> list[str]:
        """Hosts válidos del header Host (anti-cache poisoning / Host header)."""
        from urllib.parse import urlparse

        hosts = {"localhost", "127.0.0.1"}
        for url in (
            self.app_public_url,
            self.site_public_url,
            self.panel_public_url,
            self.wompi_checkout_redirect_url,
            # Evolution llama a la API por la red interna de Docker (p. ej. http://api:8000).
            self.evolution_webhook_base_url(),
            # Staging y orígenes CORS (p. ej. https://staging.omitel.net).
            *[(o.strip()) for o in (self.cors_origins or "").split(",") if o.strip()],
        ):
            host = urlparse((url or "").strip()).hostname
            if host:
                hosts.add(host)
        return sorted(hosts)

    def evolution_webhook_base_url(self) -> str:
        """URL que Evolution usa para POST de webhooks."""
        if self.evolution_webhook_internal_url:
            return self.evolution_webhook_internal_url.rstrip("/")
        base = self.app_public_url.rstrip("/")
        if not self.evolution_in_docker:
            # Evolution nativo (npm) resuelve 127.0.0.1 de forma fiable; host.docker.internal falla.
            return (
                base.replace("host.docker.internal", "127.0.0.1")
                .replace("://localhost", "://127.0.0.1")
            )
        if "localhost" in base or "127.0.0.1" in base:
            return (
                base.replace("://localhost", "://host.docker.internal")
                .replace("://127.0.0.1", "://host.docker.internal")
            )
        return base

    @field_validator("chatwoot_days_limit_import_messages")
    @classmethod
    def _cap_chatwoot_history_days(cls, value: int) -> int:
        """Evolution importa historial en bloque — >7 días satura Node/Postgres."""
        try:
            n = int(value)
        except (TypeError, ValueError):
            return 3
        return max(1, min(n, 7))

    @field_validator("chatwoot_inbox_messages_per_chat", "chatwoot_inbox_max_chats_per_sync")
    @classmethod
    def _cap_chatwoot_inbox_batch(cls, value: int) -> int:
        try:
            n = int(value)
        except (TypeError, ValueError):
            return 15
        return max(5, min(n, 50))

    @field_validator(
        "ai_history_messages",
        "ai_reply_max_tokens",
        "ai_trial_daily_reply_limit",
        "ai_paid_daily_reply_limit",
        "ai_trial_daily_classify_limit",
        "ai_paid_daily_classify_limit",
        "ai_maps_plans_per_day",
    )
    @classmethod
    def _cap_ai_limits(cls, value: int) -> int:
        try:
            n = int(value)
        except (TypeError, ValueError):
            return 200
        return max(1, min(n, 5000))

    @field_validator("deepseek_chat_model", "deepseek_classifier_model")
    @classmethod
    def _force_cheap_deepseek_model(cls, value: str) -> str:
        cleaned = (value or "").strip().lower()
        if cleaned != ALLOWED_DEEPSEEK_MODEL:
            return ALLOWED_DEEPSEEK_MODEL
        return cleaned

    @field_validator("debug", mode="before")
    @classmethod
    def _default_debug_off_in_prod(cls, value, info):
        env = (info.data.get("app_env") or "").lower()
        if env in ("production", "prod"):
            return False
        return value

    @model_validator(mode="after")
    def _apply_development_defaults(self) -> "Settings":
        env = (self.app_env or "").lower()
        if env in ("development", "dev", "local") and not self.embed_workers_in_api:
            object.__setattr__(self, "embed_workers_in_api", True)
        return self

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> "Settings":
        env = (self.app_env or "").lower()
        if env in ("production", "prod"):
            if self.secret_key.strip().lower() in _INSECURE_SECRET_KEYS or len(self.secret_key) < 32:
                raise ValueError(
                    "SECRET_KEY inseguro o ausente — define uno de ≥32 caracteres en producción"
                )
            if self.evolution_webhook_secret.strip().lower() in _INSECURE_WEBHOOK_SECRETS:
                raise ValueError(
                    "EVOLUTION_WEBHOOK_SECRET debe configurarse en producción"
                )
            if self.chatwoot_enabled and (
                self.chatwoot_webhook_secret.strip().lower() in _INSECURE_WEBHOOK_SECRETS
                or self.chatwoot_webhook_secret.startswith("dev-")
            ):
                raise ValueError("CHATWOOT_WEBHOOK_SECRET debe configurarse en producción")
            if not self.resend_api_key.strip():
                raise ValueError("RESEND_API_KEY es obligatorio en producción (enlaces de acceso)")
            if self.wompi_public_key.strip() and not self.wompi_events_secret.strip():
                raise ValueError(
                    "WOMPI_EVENTS_SECRET es obligatorio con Wompi activo (firma de los webhooks)"
                )
            if self.debug:
                object.__setattr__(self, "debug", False)
        return self


settings = Settings()
