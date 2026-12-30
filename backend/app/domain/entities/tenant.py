from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.persistence.database import Base
from app.domain.entities.enums import BillingCycle, PlanStatus, TenantPlan, WhatsAppStatus


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    business_name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    plan: Mapped[str] = mapped_column(
        String(20), nullable=False, default=TenantPlan.TRIAL.value
    )
    ai_global_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Cuenta nueva: la IA se enciende sola la primera vez que el negocio queda listo.
    ai_autostart_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    whatsapp_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=WhatsAppStatus.DISCONNECTED.value
    )
    # Único celular permitido para Omitel. Si alguien escanea otro (p. ej. personal de un asesor),
    # se rechaza el vínculo. Se fija en la primera conexión exitosa o a mano (ops).
    whatsapp_phone_lock: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    daily_bait_limit: Mapped[int] = mapped_column(nullable=False, default=10)
    trial_bait_used: Mapped[int] = mapped_column(nullable=False, default=0)
    disclaimer_accepted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Lo que el dueño de la plataforma ajusta a mano para esta empresa (límites, funciones, nota).
    platform_overrides: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Número del negocio que traía el link de prospección (?lead=57…): cruce exacto con siochat.
    lead_phone: Mapped[Optional[str]] = mapped_column(String(15), nullable=True, index=True)
    # UTM y referido con los que llegó al registrarse.
    signup_attribution: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Suscripción + bolsa de créditos de IA (20.000/mes + recargas que no vencen).
    plan_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=PlanStatus.ACTIVE.value, server_default=PlanStatus.ACTIVE.value
    )
    billing_cycle: Mapped[str] = mapped_column(
        String(20), nullable=False, default=BillingCycle.MONTHLY.value, server_default=BillingCycle.MONTHLY.value
    )
    current_period_end: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Próximo reinicio mensual de los 20.000 créditos del plan (clave para ciclos trimestral/anual).
    credits_reset_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    plan_credits: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20000, server_default="20000"
    )
    topup_credits: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    alert_80_sent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    alert_0_sent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # False = Modo Legado (shadow mode): registra consumo real pero jamás bloquea la IA ni envía alertas.
    enforce_credits: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    users: Mapped[list["User"]] = relationship(  # noqa: F821
        back_populates="tenant", cascade="all, delete-orphan"
    )
    profile: Mapped[Optional["TenantProfile"]] = relationship(  # noqa: F821
        back_populates="tenant", uselist=False, cascade="all, delete-orphan"
    )
    subscription: Mapped[Optional["Subscription"]] = relationship(  # noqa: F821
        back_populates="tenant", uselist=False, cascade="all, delete-orphan"
    )
    whatsapp_session: Mapped[Optional["WhatsAppSession"]] = relationship(  # noqa: F821
        back_populates="tenant", uselist=False, cascade="all, delete-orphan"
    )
    staff_members: Mapped[list["StaffMember"]] = relationship(  # noqa: F821
        cascade="all, delete-orphan", order_by="StaffMember.position"
    )


class TenantProfile(Base):
    __tablename__ = "tenant_profiles"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    onboarding_answers: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    industry: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    products_services: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    target_customer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    price_range: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    location_hours: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    tone: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    restrictions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Con medios de pago la IA cierra la venta sola; sin ellos le pasa el chat al dueño.
    payment_methods: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Envíos o domicilios: a dónde, cuánto cuestan, cuánto tardan (o «solo se recoge en el local»).
    delivery_info: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Promociones vigentes: la IA las usa para negociar.
    promotions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Qué ofrecer y qué no según la fecha o temporada, y qué atajo usar en cada una.
    seasonal_rules: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    maps_prospect_business: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    maps_prospect_city: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    ai_mode: Mapped[str] = mapped_column(String(20), nullable=False, default="qualify")
    ai_system_prompt: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    bait_message_template: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    quick_shortcuts: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    # Flujos: [{id, name, trigger: first_contact|asks_about, topic, steps: [...], active}]
    ai_flows: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    # Respuestas oficiales: [{name, triggers, response, review, material}]
    ai_answer_rules: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    # Calendario de cada alojamiento o espacio (enlace iCal de Airbnb, Booking, Google…).
    availability_calendars: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    # Conexión MCP con la web del negocio; los tokens van cifrados (secret_box).
    site_connection: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Tienda Shopify del plan Escala; el token de Admin va cifrado.
    shopify_connection: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Siigo Nube del plan Escala; la llave de la API va cifrada.
    siigo_connection: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Datos que salen en la cotización y el recibo. Vacío = solo el nombre del negocio.
    quote_name: Mapped[str] = mapped_column(String(120), nullable=False, default="", server_default="")
    quote_tagline: Mapped[str] = mapped_column(String(160), nullable=False, default="", server_default="")
    quote_logo_path: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    quote_nit: Mapped[str] = mapped_column(String(40), nullable=False, default="", server_default="")
    quote_phone: Mapped[str] = mapped_column(String(40), nullable=False, default="", server_default="")
    quote_address: Mapped[str] = mapped_column(String(200), nullable=False, default="", server_default="")
    schedule_open_time: Mapped[str] = mapped_column(String(5), nullable=False, default="08:00")
    schedule_close_time: Mapped[str] = mapped_column(String(5), nullable=False, default="18:00")
    schedule_slot_minutes: Mapped[int] = mapped_column(nullable=False, default=60)
    # Pausa del día (almuerzo): no se ofrecen ni agendan citas en ese rato.
    schedule_break_start: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    schedule_break_end: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    ai_booking_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Cómo llama el negocio a quien atiende: "barbero", "estilista"… Vacío = "profesional".
    staff_label: Mapped[str] = mapped_column(String(40), nullable=False, default="", server_default="")
    # [{"name": str, "phone": "+57…", "scope": "all" | "sales"}]
    alert_recipients: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    alert_threshold: Mapped[int] = mapped_column(nullable=False, default=10)
    # Horas sin respuesta del cliente antes de que la IA le escriba una vez más. 0 = nunca.
    followup_hours: Mapped[int] = mapped_column(nullable=False, default=4, server_default="4")
    # Apagado: el negocio no le escribe al cliente para recordarle la cita.
    appointment_reminders: Mapped[bool] = mapped_column(nullable=False, default=False, server_default="true")
    # Permiso para crear las citas en el Google Calendar del dueño. Va cifrado.
    google_calendar_refresh_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    google_calendar_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Calendario secundario que Omitel crea en esa cuenta. No se toca el calendario personal.
    google_calendar_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Con el calendario conectado, cada cita nueva sale con su enlace de Meet.
    google_calendar_meet: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # Hoja que Omitel crea en el Google del negocio. Solo esa hoja: drive.file.
    google_sheets_refresh_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    google_sheets_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    google_sheets_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    google_sheets_last_error: Mapped[Optional[str]] = mapped_column(String(240), nullable=True)
    google_sheets_synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Buzón de la empresa. El correo de una venta cerrada sale de aquí, no de Omitel.
    mail_provider: Mapped[str] = mapped_column(String(20), nullable=False, default="", server_default="")
    mail_from: Mapped[str] = mapped_column(String(180), nullable=False, default="", server_default="")
    mail_username: Mapped[str] = mapped_column(String(180), nullable=False, default="", server_default="")
    mail_host: Mapped[str] = mapped_column(String(180), nullable=False, default="", server_default="")
    mail_port: Mapped[int] = mapped_column(nullable=False, default=587, server_default="587")
    mail_password: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # manual = una persona lo envía · ai = sale solo cuando se cierra la venta
    mail_mode: Mapped[str] = mapped_column(String(12), nullable=False, default="manual", server_default="manual")
    mail_recipients: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    mail_last_error: Mapped[Optional[str]] = mapped_column(String(240), nullable=True)
    # Lo que vale en promedio un servicio o venta: convierte las citas de la IA en plata.
    avg_ticket_cop: Mapped[Optional[int]] = mapped_column(nullable=True)
    # Mes ("2026-09") del último resumen de resultados enviado al dueño.
    results_report_sent_for: Mapped[Optional[str]] = mapped_column(String(7), nullable=True)
    # Cómo atendía el WhatsApp antes de Omitel, sacado del historial al vincular. Solo números.
    whatsapp_diagnostic: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    tenant: Mapped["Tenant"] = relationship(back_populates="profile")
