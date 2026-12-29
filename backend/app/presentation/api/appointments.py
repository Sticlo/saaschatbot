from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.application.appointments.google_calendar_service import (
    CalendarError,
    calendar_status,
    disconnect_calendar,
    set_calendar_meet,
    start_calendar_connect,
    sync_appointment_calendar,
)
from app.application.appointments.appointment_service import (
    all_staff,
    build_day_view,
    create_appointment,
    delete_appointment,
    get_schedule,
    list_upcoming_appointments,
    SlotTakenError,
    parse_slot_to_datetimes,
    staff_to_dict,
    update_appointment,
    update_schedule,
)
from app.application.appointments.staff_notify import build_staff_notice, send_staff_notice
from app.application.appointments.staff_service import (
    StaffError,
    create_staff,
    delete_staff,
    update_staff,
    upcoming_count,
)
from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
from app.application.billing.tenant_service import log_audit
from app.application.billing.plan_service import GOOGLE_PLAN_MESSAGE, google_calendar_allowed
from app.application.platform.tenant_overrides import feature_allowed
from app.domain.entities import Appointment, Tenant
from app.infrastructure.persistence.database import get_db
from app.presentation.schemas.appointments import (
    AppointmentCalendarConnectResponse,
    AppointmentCalendarResponse,
    AppointmentCalendarUpdate,
    AppointmentCreateRequest,
    AppointmentDayResponse,
    AppointmentResponse,
    AppointmentScheduleResponse,
    AppointmentScheduleUpdate,
    AppointmentUpcomingResponse,
    AppointmentUpdateRequest,
    StaffMemberRequest,
    StaffMemberResponse,
    _parse_day,
)
from app.shared.core.deps import RequireAgent, RequireOwner, RequireViewer

router = APIRouter(prefix="/appointments", tags=["appointments"])


def _to_response(row) -> AppointmentResponse:
    return AppointmentResponse(
        id=str(row.id),
        conversation_id=str(row.conversation_id) if row.conversation_id else None,
        staff_id=str(row.staff_id) if row.staff_id else None,
        staff_name=row.staff.name if row.staff else "",
        starts_at=row.starts_at.isoformat(),
        ends_at=row.ends_at.isoformat(),
        client_name=row.client_name,
        client_phone=row.client_phone,
        notes=row.notes or "",
        meeting_url=row.meeting_url or "",
    )


def _schedule_response(profile, *, booking_allowed: bool = True) -> AppointmentScheduleResponse:
    schedule = get_schedule(profile)
    return AppointmentScheduleResponse(
        open_time=schedule.open_time,
        close_time=schedule.close_time,
        slot_minutes=schedule.slot_minutes,
        break_start=schedule.break_start or "",
        break_end=schedule.break_end or "",
        ai_booking_enabled=bool(profile.ai_booking_enabled) and booking_allowed,
        ai_booking_allowed=booking_allowed,
        staff_label=profile.staff_label or "",
        appointment_reminders=False,
    )


def _booking_allowed(db: Session, tenant_id) -> bool:
    return feature_allowed(db.get(Tenant, tenant_id), "ai_booking")


def _google_allowed(db: Session, tenant_id) -> bool:
    return google_calendar_allowed(db, db.get(Tenant, tenant_id))


def _notify_staff(background: BackgroundTasks, db: Session, row: Appointment, kind: str) -> None:
    notice = build_staff_notice(db.get(Tenant, row.tenant_id), row, kind=kind)
    if notice is not None:
        background.add_task(send_staff_notice, notice)


@router.get("/schedule", response_model=AppointmentScheduleResponse)
def get_appointment_schedule(current: RequireViewer, db: Session = Depends(get_db)):
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    db.commit()
    return _schedule_response(profile, booking_allowed=_booking_allowed(db, current.tenant_id))


@router.put("/schedule", response_model=AppointmentScheduleResponse)
def put_appointment_schedule(
    body: AppointmentScheduleUpdate,
    request: Request,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    try:
        schedule = update_schedule(
            profile,
            open_time=body.open_time,
            close_time=body.close_time,
            slot_minutes=body.slot_minutes,
            break_start=body.break_start,
            break_end=body.break_end,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    booking_allowed = _booking_allowed(db, current.tenant_id)
    if body.ai_booking_enabled is not None:
        if body.ai_booking_enabled and not booking_allowed:
            raise HTTPException(
                status_code=403, detail="Tu plan no incluye que la IA agende citas. Escríbenos para activarlo."
            )
        profile.ai_booking_enabled = body.ai_booking_enabled
    if body.staff_label is not None:
        profile.staff_label = " ".join(body.staff_label.split()).lower()[:40]
    # Los recordatorios de cita no se vuelven a encender: escribirle al cliente solos
    # puede hacer que bloqueen el número del negocio.
    profile.appointment_reminders = False
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="appointments.schedule_updated",
        details={
            "open_time": schedule.open_time,
            "close_time": schedule.close_time,
            "slot_minutes": schedule.slot_minutes,
            "break": f"{schedule.break_start}-{schedule.break_end}" if schedule.break_start else "",
            "ai_booking_enabled": bool(profile.ai_booking_enabled),
        },
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return _schedule_response(profile, booking_allowed=booking_allowed)


# --- Equipo -------------------------------------------------------------------------------


def _staff_response(db: Session, staff) -> StaffMemberResponse:
    return StaffMemberResponse(**staff_to_dict(staff), upcoming_count=upcoming_count(db, staff.id))


@router.get("/staff", response_model=list[StaffMemberResponse])
def list_staff_members(current: RequireViewer, db: Session = Depends(get_db)):
    return [_staff_response(db, s) for s in all_staff(db, current.tenant_id)]


@router.post("/staff", response_model=StaffMemberResponse, status_code=201)
def post_staff_member(
    body: StaffMemberRequest,
    request: Request,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    first_member = not all_staff(db, current.tenant_id)
    try:
        staff = create_staff(db, tenant_id=current.tenant_id, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Armar el equipo es decir «damos citas»: sin esto la IA le pasa al dueño a quien pide cita.
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    booking_turned_on = (
        first_member and not profile.ai_booking_enabled and _booking_allowed(db, current.tenant_id)
    )
    if booking_turned_on:
        profile.ai_booking_enabled = True
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="appointments.staff_created",
        details={"staff_id": str(staff.id), "name": staff.name, "ai_booking_turned_on": booking_turned_on},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return _staff_response(db, staff)


@router.patch("/staff/{staff_id}", response_model=StaffMemberResponse)
def patch_staff_member(
    staff_id: uuid.UUID,
    body: StaffMemberRequest,
    request: Request,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    try:
        staff = update_staff(db, tenant_id=current.tenant_id, staff_id=staff_id, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="appointments.staff_updated",
        details={"staff_id": str(staff.id), "name": staff.name, "is_active": staff.is_active},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return _staff_response(db, staff)


@router.delete("/staff/{staff_id}", status_code=204)
def remove_staff_member(
    staff_id: uuid.UUID,
    request: Request,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    try:
        delete_staff(db, tenant_id=current.tenant_id, staff_id=staff_id)
    except StaffError as exc:
        status = 404 if "no está en tu equipo" in str(exc) else 409
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="appointments.staff_deleted",
        details={"staff_id": str(staff_id)},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()


# --- Calendario de Google ------------------------------------------------------------------


def _calendar_response(profile, *, allowed: bool) -> AppointmentCalendarResponse:
    payload = calendar_status(profile)
    payload["allowed"] = allowed
    return AppointmentCalendarResponse.model_validate(payload)


@router.get("/calendar", response_model=AppointmentCalendarResponse)
def get_appointment_calendar(current: RequireViewer, db: Session = Depends(get_db)):
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    db.commit()
    return _calendar_response(profile, allowed=_google_allowed(db, current.tenant_id))


@router.post("/calendar/connect", response_model=AppointmentCalendarConnectResponse)
def connect_appointment_calendar(current: RequireOwner, db: Session = Depends(get_db)):
    if not _google_allowed(db, current.tenant_id):
        raise HTTPException(status_code=403, detail=GOOGLE_PLAN_MESSAGE)
    get_or_create_tenant_profile(db, current.tenant_id)
    db.commit()
    try:
        url = start_calendar_connect(tenant_id=current.tenant_id, user_id=current.id)
    except CalendarError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AppointmentCalendarConnectResponse(url=url)


@router.put("/calendar", response_model=AppointmentCalendarResponse)
def update_appointment_calendar(
    body: AppointmentCalendarUpdate,
    current: RequireOwner,
    db: Session = Depends(get_db),
):
    if not _google_allowed(db, current.tenant_id):
        raise HTTPException(status_code=403, detail=GOOGLE_PLAN_MESSAGE)
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    try:
        set_calendar_meet(db, profile, body.meet)
    except CalendarError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    db.refresh(profile)
    return _calendar_response(profile, allowed=True)


@router.delete("/calendar", response_model=AppointmentCalendarResponse)
def disconnect_appointment_calendar(current: RequireOwner, db: Session = Depends(get_db)):
    profile = get_or_create_tenant_profile(db, current.tenant_id)
    disconnect_calendar(profile)
    db.commit()
    return _calendar_response(profile, allowed=_google_allowed(db, current.tenant_id))


# --- Citas --------------------------------------------------------------------------------


@router.get("/day", response_model=AppointmentDayResponse)
def get_appointment_day(
    current: RequireViewer,
    db: Session = Depends(get_db),
    day: str = Query(..., description="YYYY-MM-DD"),
    staff_id: Optional[uuid.UUID] = Query(default=None),
):
    try:
        parsed_day = _parse_day(day)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = build_day_view(db, tenant_id=current.tenant_id, day=parsed_day, staff_id=staff_id)
    db.commit()
    return AppointmentDayResponse.model_validate(payload)


@router.get("/upcoming", response_model=AppointmentUpcomingResponse)
def get_upcoming_appointments(
    current: RequireViewer,
    db: Session = Depends(get_db),
    staff_id: Optional[uuid.UUID] = Query(default=None),
):
    payload = list_upcoming_appointments(db, tenant_id=current.tenant_id, staff_id=staff_id)
    return AppointmentUpcomingResponse.model_validate(payload)


@router.post("", response_model=AppointmentResponse, status_code=201)
def post_appointment(
    body: AppointmentCreateRequest,
    request: Request,
    background: BackgroundTasks,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    try:
        parsed_day = _parse_day(body.date)
        starts_at, ends_at = parse_slot_to_datetimes(parsed_day, body.start_time, body.end_time)
        row = create_appointment(
            db,
            tenant_id=current.tenant_id,
            starts_at=starts_at,
            ends_at=ends_at,
            client_name=body.client_name,
            client_phone=body.client_phone,
            notes=body.notes,
            conversation_id=body.conversation_id,
            staff_id=body.staff_id,
            meeting_url=body.meeting_url,
        )
    except SlotTakenError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="appointments.created",
        details={"appointment_id": str(row.id), "client_name": row.client_name},
        ip_address=request.client.host if request.client else None,
    )
    tenant = db.get(Tenant, current.tenant_id)
    if tenant is not None:
        sync_appointment_calendar(db, tenant, row)
    db.commit()
    db.refresh(row)
    _notify_staff(background, db, row, "new")
    return _to_response(row)


@router.patch("/{appointment_id}", response_model=AppointmentResponse)
def patch_appointment(
    appointment_id: uuid.UUID,
    body: AppointmentUpdateRequest,
    request: Request,
    background: BackgroundTasks,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    starts_at = None
    ends_at = None
    if body.date and body.start_time and body.end_time:
        try:
            parsed_day = _parse_day(body.date)
            starts_at, ends_at = parse_slot_to_datetimes(
                parsed_day, body.start_time, body.end_time
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif any([body.date, body.start_time, body.end_time]):
        raise HTTPException(
            status_code=400,
            detail="Para cambiar horario envía date, start_time y end_time",
        )

    previous = db.query(Appointment).filter(
        Appointment.id == appointment_id, Appointment.tenant_id == current.tenant_id
    ).first()
    old_staff_id = previous.staff_id if previous else None
    old_start = previous.starts_at if previous else None
    old_notice = (
        build_staff_notice(db.get(Tenant, current.tenant_id), previous, kind="cancelled") if previous else None
    )
    extra = {"staff_id": body.staff_id} if "staff_id" in body.model_fields_set else {}
    if "meeting_url" in body.model_fields_set:
        extra["meeting_url"] = body.meeting_url
    try:
        row = update_appointment(
            db,
            tenant_id=current.tenant_id,
            appointment_id=appointment_id,
            client_name=body.client_name,
            client_phone=body.client_phone,
            notes=body.notes,
            starts_at=starts_at,
            ends_at=ends_at,
            **extra,
        )
    except SlotTakenError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="appointments.updated",
        details={"appointment_id": str(row.id)},
        ip_address=request.client.host if request.client else None,
    )
    tenant = db.get(Tenant, current.tenant_id)
    if tenant is not None:
        sync_appointment_calendar(db, tenant, row)
    db.commit()
    db.refresh(row)
    if row.staff_id != old_staff_id:
        if old_notice is not None:
            background.add_task(send_staff_notice, old_notice)
        _notify_staff(background, db, row, "new")
    elif row.starts_at != old_start:
        _notify_staff(background, db, row, "moved")
    return _to_response(row)


@router.delete("/{appointment_id}", status_code=204)
def remove_appointment(
    appointment_id: uuid.UUID,
    request: Request,
    background: BackgroundTasks,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    row = db.query(Appointment).filter(
        Appointment.id == appointment_id, Appointment.tenant_id == current.tenant_id
    ).first()
    notice = None
    if row is not None and row.ends_at > datetime.now(timezone.utc):
        notice = build_staff_notice(db.get(Tenant, row.tenant_id), row, kind="cancelled")
    if row is not None:
        tenant = db.get(Tenant, current.tenant_id)
        if tenant is not None:
            sync_appointment_calendar(db, tenant, row, deleted=True)
    try:
        delete_appointment(db, tenant_id=current.tenant_id, appointment_id=appointment_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    log_audit(
        db,
        tenant_id=current.tenant_id,
        user_id=current.id,
        action="appointments.deleted",
        details={"appointment_id": str(appointment_id)},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    if notice is not None:
        background.add_task(send_staff_notice, notice)
