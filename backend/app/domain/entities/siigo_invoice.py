from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.database import Base


class SiigoInvoice(Base):
    """Factura que Siigo emitió por un pedido ya pagado. El PDF se pide a Siigo al abrirlo."""

    __tablename__ = "siigo_invoices"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    order_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    siigo_id: Mapped[str] = mapped_column(String(64), nullable=False)
    number: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    stamp_status: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    cufe: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    stamp_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    customer_identification: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    total_cop: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
