"""Los recordatorios de cita por WhatsApp quedan apagados.

Escribirle al cliente por iniciativa propia, aunque ya haya hablado con el negocio,
puede hacer que bloqueen el número. La cita se confirma en el chat cuando el cliente
escribe; el negocio le recuerda desde ahí si hace falta."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.domain.entities import Appointment, Tenant


def send_reminder(db: Session, tenant: Tenant, appointment: Appointment, now: datetime) -> bool:
    return False


def sweep_once(now: Optional[datetime] = None, *, gap=None) -> int:
    return 0


def start_reminder_sweeper() -> None:
    return None


def stop_reminder_sweeper() -> None:
    return None
