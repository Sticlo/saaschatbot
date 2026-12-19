from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.persistence.database import Base
from app.domain.entities.enums import ConversationMode, ConversationStatus


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "contact_phone",
            "whatsapp_connection_id",
            name="uq_conversations_tenant_phone_connection",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    whatsapp_connection_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    contact_phone: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    contact_jid: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    contact_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ConversationMode.AUTO.value
    )
    ai_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ai_set_by_agent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Prendida a mano con la IA global apagada: este chat responde aunque los demás no.
    ai_override_global: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    followup_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    bait_sent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    imported_legacy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ConversationStatus.ACTIVE.value
    )
    interest_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    chatwoot_conversation_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    unread_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Lo que la IA recuerda del cliente, una nota por línea; el dueño puede corregirlo en el panel.
    client_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Quién marcó el chat (asesora). Pegajoso: otra asesora no lo quita; el dueño sí reasigna.
    assigned_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    last_message_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Último anuncio de clic a WhatsApp que abrió este chat. El click id no sale al panel.
    ad_source_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True, index=True)
    ad_source_type: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    ad_headline: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    ad_body: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    ad_source_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    ad_ctwa_clid: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    ad_referred_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    messages: Mapped[list["Message"]] = relationship(  # noqa: F821
        back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    direction: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    body: Mapped[str] = mapped_column(String(65535), nullable=False, default="")
    # Notas de voz: None = sin transcribir, "" = se intentó y no había voz entendible.
    transcript: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    evolution_message_id: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True, index=True
    )
    chatwoot_message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    # Respuesta a otro mensaje: su id de WhatsApp y el texto citado (el original puede no estar aquí).
    quoted_evolution_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    quoted_body: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")
