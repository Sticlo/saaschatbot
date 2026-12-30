from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.database import Base


class SalesDocument(Base):
    """Cotización o recibo de un negocio. El PDF se arma con estos datos al descargarlo o enviarlo."""

    __tablename__ = "sales_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_sales_documents_tenant_number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # quote = propuesta · receipt = recibo de un pago ya confirmado
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    number: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    order_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    client_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    client_phone: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    profile_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("quote_profiles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Datos que pidió el cotizador: razón social, NIT, contacto…
    client_fields: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    # Archivos que el cliente mandó o el negocio subió: RUT, cámara de comercio…
    attachments: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    items: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    valid_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    total_cop: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Texto del pedido cuando el total no venía en pesos exactos.
    total_label: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    payment_label: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
