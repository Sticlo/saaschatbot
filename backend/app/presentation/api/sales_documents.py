from __future__ import annotations

import base64
import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.application.ai.ai_service import pause_ai_for_human
from app.application.billing.plan_service import QUOTES_PLAN_MESSAGE, quotes_allowed
from app.application.billing.tenant_service import log_audit
from app.application.realtime.realtime_service import publish_conversation_updated
from app.application.sales import document_service
from app.application.sales.quote_profiles import QuoteError
from app.application.sales.logo_store import LogoError, logo_file
from app.application.sales.quote_assist import draft_quote
from app.application.sales.quote_files import QuoteFileError, save_pending
from app.application.sales.quote_from_photo import draft_from_photo
from app.application.sales.quote_from_sheet import draft_from_sheet
from app.application.sales import quote_profiles
from app.domain.entities import Product
from app.application.whatsapp.messaging_policy import MessagingPolicyError
from app.application.whatsapp.whatsapp_gateway import WhatsAppGatewayError
from app.application.whatsapp.whatsapp_service import send_document_data_message
from app.application.whatsapp.whatsapp_status import can_send_whatsapp
from app.domain.entities import Conversation, Tenant, WhatsAppSession
from app.domain.entities.enums import MessageSource
from app.infrastructure.evolution.evolution_client import EvolutionAPIError
from app.infrastructure.persistence.database import get_db
from app.shared.core.deps import RequireAgent, RequireViewer
from app.shared.core.rate_limit import enforce_rate_limit

router = APIRouter(prefix="/sales-documents", tags=["sales-documents"])


class IdentityBody(BaseModel):
    name: str = Field(default="", max_length=120)
    tagline: str = Field(default="", max_length=160)
    nit: str = Field(default="", max_length=40)
    phone: str = Field(default="", max_length=40)
    address: str = Field(default="", max_length=200)


class AssistBody(BaseModel):
    text: str = Field(min_length=3, max_length=1000)


class QuoteItem(BaseModel):
    name: str = Field(max_length=120)
    qty: int = 1
    unit_price_cop: int = 0
    detail: str = Field(default="", max_length=160)


class QuoteAttachment(BaseModel):
    id: Optional[str] = None
    message_id: Optional[str] = None
    file_id: Optional[str] = None
    label: str = Field(default="", max_length=60)
    filename: str = Field(default="", max_length=80)


class QuoteBody(BaseModel):
    client_name: str = Field(default="", max_length=255)
    client_phone: str = Field(default="", max_length=64)
    conversation_id: Optional[str] = None
    profile_id: Optional[str] = None
    client_fields: dict[str, str] = Field(default_factory=dict)
    attachments: list[QuoteAttachment] = Field(default_factory=list)
    items: list[QuoteItem]
    notes: str = Field(default="", max_length=1000)
    valid_days: int = 8


class ProfileBody(BaseModel):
    name: str = Field(max_length=80)
    pricing: str = Field(default="inventory", max_length=16)
    fields: list[dict[str, Any]] = Field(default_factory=list)
    price_lines: list[dict[str, Any]] = Field(default_factory=list)
    notes: str = Field(default="", max_length=1000)
    use_chat: bool = True


class ReceiptBody(BaseModel):
    order_id: uuid.UUID
    payment_confirmed: bool = False


class SendBody(BaseModel):
    conversation_id: uuid.UUID


def _tenant(db: Session, tenant_id) -> Tenant:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Negocio no encontrado")
    return tenant


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, QuoteError):
        code = 403 if str(exc) == QUOTES_PLAN_MESSAGE else 422
        return HTTPException(status_code=code, detail=str(exc))
    raise exc


@router.get("")
def list_sales_documents(current: RequireViewer, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    allowed = quotes_allowed(db, tenant)
    rows = document_service.list_documents(db, tenant.id)
    profiles = quote_profiles.ensure_starters(db, tenant) if allowed else []
    db.commit()
    return {
        "allowed": allowed,
        "message": "" if allowed else QUOTES_PLAN_MESSAGE,
        "business": document_service.public_identity(document_service.business_identity(db, tenant)),
        "documents": [document_service.document_to_dict(row) for row in rows],
        "profiles": [quote_profiles.profile_to_dict(row) for row in profiles],
    }


@router.put("/identity")
def save_identity(body: IdentityBody, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    if not quotes_allowed(db, tenant):
        raise HTTPException(status_code=403, detail=QUOTES_PLAN_MESSAGE)
    saved = document_service.save_identity(
        db,
        tenant,
        name=body.name,
        tagline=body.tagline,
        nit=body.nit,
        phone=body.phone,
        address=body.address,
    )
    db.commit()
    return saved


@router.post("/assist")
def assist_quote(body: AssistBody, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    if not quotes_allowed(db, tenant):
        raise HTTPException(status_code=403, detail=QUOTES_PLAN_MESSAGE)
    products = db.query(Product).filter(Product.tenant_id == tenant.id).all()
    try:
        return draft_quote(body.text, products)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/logo")
def get_logo(current: RequireViewer, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    identity = document_service.business_identity(db, tenant)
    db.commit()
    if not identity.get("logo_path"):
        raise HTTPException(status_code=404, detail="Todavía no hay logo.")
    return Response(content=logo_file(tenant.id).read_bytes(), media_type="image/png")


@router.post("/logo")
async def upload_logo(
    current: RequireAgent,
    db: Session = Depends(get_db),
    file: UploadFile = File(...),
):
    tenant = _tenant(db, current.tenant_id)
    if not quotes_allowed(db, tenant):
        raise HTTPException(status_code=403, detail=QUOTES_PLAN_MESSAGE)
    raw = await file.read()
    try:
        saved = document_service.save_business_logo(db, tenant, raw)
    except LogoError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return saved


@router.delete("/logo")
def remove_logo(current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    if not quotes_allowed(db, tenant):
        raise HTTPException(status_code=403, detail=QUOTES_PLAN_MESSAGE)
    saved = document_service.clear_business_logo(db, tenant)
    db.commit()
    return saved


@router.get("/profiles")
def list_profiles(current: RequireViewer, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    if not quotes_allowed(db, tenant):
        raise HTTPException(status_code=403, detail=QUOTES_PLAN_MESSAGE)
    rows = quote_profiles.ensure_starters(db, tenant)
    db.commit()
    return {"profiles": [quote_profiles.profile_to_dict(row) for row in rows]}


@router.post("/profiles/from-photo")
async def profile_from_photo(
    current: RequireAgent,
    db: Session = Depends(get_db),
    file: UploadFile = File(...),
):
    tenant = _tenant(db, current.tenant_id)
    if not quotes_allowed(db, tenant):
        raise HTTPException(status_code=403, detail=QUOTES_PLAN_MESSAGE)
    enforce_rate_limit(
        f"quote-photo:{current.tenant_id}",
        limit=20,
        window_seconds=3600,
        message="Leíste muchas tablas seguidas. Espera un momento.",
    )
    raw = await file.read()
    try:
        return draft_from_photo(raw, mime=file.content_type or "")
    except QuoteError as exc:
        raise _fail(exc) from exc


@router.post("/profiles/from-sheet")
async def profile_from_sheet(
    current: RequireAgent,
    db: Session = Depends(get_db),
    file: UploadFile = File(...),
):
    tenant = _tenant(db, current.tenant_id)
    if not quotes_allowed(db, tenant):
        raise HTTPException(status_code=403, detail=QUOTES_PLAN_MESSAGE)
    enforce_rate_limit(
        f"quote-sheet:{current.tenant_id}",
        limit=30,
        window_seconds=3600,
        message="Subiste muchas tablas seguidas. Espera un momento.",
    )
    raw = await file.read()
    try:
        return draft_from_sheet(raw, file.filename or "")
    except QuoteError as exc:
        raise _fail(exc) from exc


@router.post("/profiles", status_code=201)
def create_profile(body: ProfileBody, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        row = quote_profiles.save_profile(db, tenant, body.model_dump())
    except (QuoteError, LookupError) as exc:
        db.rollback()
        raise _fail(exc) from exc
    db.commit()
    db.refresh(row)
    return quote_profiles.profile_to_dict(row)


@router.put("/profiles/{profile_id}")
def update_profile(profile_id: uuid.UUID, body: ProfileBody, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        row = quote_profiles.save_profile(db, tenant, body.model_dump(), profile_id)
    except (QuoteError, LookupError) as exc:
        db.rollback()
        raise _fail(exc) from exc
    db.commit()
    db.refresh(row)
    return quote_profiles.profile_to_dict(row)


@router.delete("/profiles/{profile_id}")
def remove_profile(profile_id: uuid.UUID, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        quote_profiles.delete_profile(db, tenant, profile_id)
    except (QuoteError, LookupError) as exc:
        db.rollback()
        raise _fail(exc) from exc
    db.commit()
    return {"ok": True}


@router.get("/chats/{conversation_id}/materials")
def chat_materials(conversation_id: uuid.UUID, current: RequireViewer, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        found = quote_profiles.chat_materials(db, tenant, conversation_id)
    except (QuoteError, LookupError) as exc:
        raise _fail(exc) from exc
    return found


@router.post("/files")
async def upload_quote_file(
    current: RequireAgent,
    db: Session = Depends(get_db),
    file: UploadFile = File(...),
):
    tenant = _tenant(db, current.tenant_id)
    if not quotes_allowed(db, tenant):
        raise HTTPException(status_code=403, detail=QUOTES_PLAN_MESSAGE)
    enforce_rate_limit(
        f"quote-file:{current.tenant_id}",
        limit=40,
        window_seconds=3600,
        message="Subiste muchos archivos seguidos. Espera un momento.",
    )
    raw = await file.read()
    try:
        saved = save_pending(tenant.id, raw, filename=file.filename or "documento", mime=file.content_type or "")
    except QuoteFileError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return saved


@router.post("", status_code=201)
def create_quote(body: QuoteBody, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        row = document_service.create_quote(db, tenant, body.model_dump())
    except (QuoteError, LookupError) as exc:
        db.rollback()
        raise _fail(exc) from exc
    db.commit()
    db.refresh(row)
    return document_service.document_to_dict(row)


@router.patch("/{document_id}")
def update_quote(document_id: uuid.UUID, body: QuoteBody, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        row = document_service.update_quote(db, tenant, document_id, body.model_dump())
    except (QuoteError, LookupError) as exc:
        db.rollback()
        raise _fail(exc) from exc
    db.commit()
    db.refresh(row)
    return document_service.document_to_dict(row)


@router.post("/receipts", status_code=201)
def create_receipt(body: ReceiptBody, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        row = document_service.issue_receipt(
            db, tenant, body.order_id, payment_confirmed=body.payment_confirmed
        )
    except (QuoteError, LookupError) as exc:
        db.rollback()
        raise _fail(exc) from exc
    db.commit()
    db.refresh(row)
    return document_service.document_to_dict(row)


@router.delete("/{document_id}")
def remove_quote(document_id: uuid.UUID, current: RequireAgent, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        document_service.delete_quote(db, tenant, document_id)
    except (QuoteError, LookupError) as exc:
        db.rollback()
        raise _fail(exc) from exc
    db.commit()
    return {"ok": True}


@router.get("/{document_id}/files/{attachment_id}")
def download_attachment(
    document_id: uuid.UUID,
    attachment_id: uuid.UUID,
    current: RequireViewer,
    db: Session = Depends(get_db),
):
    tenant = _tenant(db, current.tenant_id)
    try:
        raw, mime, filename = document_service.attachment_bytes(db, tenant, document_id, attachment_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    safe = "".join(ch for ch in filename if ch.isalnum() or ch in "._-") or "documento"
    return Response(
        content=raw,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="{safe}"'},
    )


@router.get("/{document_id}/pdf")
def download_pdf(document_id: uuid.UUID, current: RequireViewer, db: Session = Depends(get_db)):
    tenant = _tenant(db, current.tenant_id)
    try:
        raw, filename = document_service.document_pdf(db, tenant, document_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=raw,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/{document_id}/send")
def send_document(
    document_id: uuid.UUID,
    body: SendBody,
    request: Request,
    current: RequireAgent,
    db: Session = Depends(get_db),
):
    tenant = _tenant(db, current.tenant_id)
    enforce_rate_limit(
        f"sales-document:{current.tenant_id}",
        limit=30,
        window_seconds=600,
        message="Enviaste muchos documentos seguidos. Espera un momento.",
    )
    try:
        row = document_service.get_document(db, tenant.id, document_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == body.conversation_id, Conversation.tenant_id == tenant.id)
        .first()
    )
    session = db.query(WhatsAppSession).filter(WhatsAppSession.tenant_id == tenant.id).first()
    if conversation is None or session is None:
        raise HTTPException(status_code=404, detail="Conversación o WhatsApp no encontrado")
    ok, reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        raise HTTPException(status_code=409, detail=reason)
    raw, filename = document_service.document_pdf(db, tenant, row.id)
    caption = (
        f"Te comparto el recibo {row.number}."
        if row.kind == "receipt"
        else f"Te comparto la cotización {row.number}."
    )
    try:
        if pause_ai_for_human(conversation, reason="agent_document"):
            db.flush()
            publish_conversation_updated(tenant.id, conversation)
        send_document_data_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            data_b64=base64.b64encode(raw).decode("ascii"),
            mimetype="application/pdf",
            file_name=filename,
            caption=caption,
            source=MessageSource.AGENT.value,
        )
    except (EvolutionAPIError, WhatsAppGatewayError, MessagingPolicyError) as exc:
        db.rollback()
        code = 403 if isinstance(exc, MessagingPolicyError) else 502
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    row.conversation_id = conversation.id
    document_service.mark_sent(db, row)
    log_audit(
        db,
        tenant_id=tenant.id,
        user_id=current.id,
        action="sales_document.sent",
        details={"document_id": str(row.id), "kind": row.kind, "number": row.number},
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    db.refresh(row)
    return document_service.document_to_dict(row)
