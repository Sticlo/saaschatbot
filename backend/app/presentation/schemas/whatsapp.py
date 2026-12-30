from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.shared.core.phone import format_contact_display_phone, resolve_display_name


class WhatsAppConnectRequest(BaseModel):
    # Con número se vincula con código de 8 letras en vez de QR.
    phone: Optional[str] = Field(default=None, max_length=32)


class WhatsAppMetaConnectRequest(BaseModel):
    """Credenciales Cloud API (Meta / BSP). Sin QR."""

    phone_number_id: str = Field(min_length=5, max_length=64)
    access_token: str = Field(min_length=20, max_length=4096)
    waba_id: Optional[str] = Field(default=None, max_length=64)
    display_phone: Optional[str] = Field(default=None, max_length=32)


class WhatsAppEmbeddedSignupCompleteRequest(BaseModel):
    """Resultado de Embedded Signup (FB.login code + datos de la sesión)."""

    code: str = Field(min_length=8, max_length=2048)
    phone_number_id: Optional[str] = Field(default=None, max_length=64)
    waba_id: str = Field(min_length=5, max_length=64)
    coexistence: bool = False


class WhatsAppEmbeddedSignupConfigResponse(BaseModel):
    enabled: bool
    allowed: bool = False
    app_id: Optional[str] = None
    config_id: Optional[str] = None
    graph_api_version: str = "v21.0"
    feature_type: Optional[str] = None


class WhatsAppConnectResponse(BaseModel):
    instance_name: str
    status: str
    provider: str = "evolution"
    qr_base64: Optional[str] = None
    qr_updated_at: Optional[datetime] = None
    phone_number: Optional[str] = None
    pairing_code: Optional[str] = None
    meta_phone_number_id: Optional[str] = None
    official_migration: bool = False


class WhatsAppStatusResponse(BaseModel):
    instance_name: str
    status: str
    provider: str = "evolution"
    phone_number: Optional[str] = None
    # Número fijo del negocio: el único que Omitel acepta al vincular.
    phone_lock: Optional[str] = None
    qr_base64: Optional[str] = None
    qr_updated_at: Optional[datetime] = None
    pairing_code: Optional[str] = None
    link_error: Optional[str] = None
    last_connected_at: Optional[datetime] = None
    last_disconnected_at: Optional[datetime] = None
    chatwoot_inbox_url: Optional[str] = None
    meta_phone_number_id: Optional[str] = None
    official_migration: bool = False
    legacy_qr_allowed: bool = False


class SendMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4096)
    reply_to_message_id: Optional[uuid.UUID] = None


class SendShortcutRequest(BaseModel):
    shortcut_id: str = Field(min_length=1, max_length=64)


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    contact_phone: str
    contact_jid: Optional[str] = None
    contact_name: str
    mode: str
    ai_active: bool
    ai_override_global: bool = False
    bait_sent: bool
    imported_legacy: bool = False
    status: str
    interest_status: Optional[str] = None
    client_notes: Optional[str] = None
    is_archived: bool = False
    unread_count: int
    last_message_at: Optional[datetime]
    created_at: datetime
    display_name: str = ""
    display_phone: str = ""
    last_message_preview: str = ""
    assigned_user_id: Optional[uuid.UUID] = None
    assignee_name: str = ""
    assignee_color: Optional[str] = None
    from_ad: bool = False
    ad_headline: Optional[str] = None
    ad_body: Optional[str] = None
    ad_source_id: Optional[str] = None


class ConversationAssigneeUpdate(BaseModel):
    user_id: Optional[uuid.UUID] = None


def serialize_conversation(
    conversation,
    *,
    display_name_override: str | None = None,
    last_message_preview: str = "",
    linked_phone: str | None = None,
    assignee_name: str = "",
    assignee_color: str | None = None,
) -> dict:
    from app.shared.core.phone import is_placeholder_contact_name

    jid = getattr(conversation, "contact_jid", None) or ""
    if not is_placeholder_contact_name(
        conversation.contact_name, conversation.contact_phone
    ):
        resolved_name = str(conversation.contact_name or "").strip()
    elif display_name_override:
        resolved_name = display_name_override
    else:
        resolved_name = resolve_display_name(
            conversation.contact_name,
            conversation.contact_phone,
            contact_jid=jid,
        )
    assigned_id = getattr(conversation, "assigned_user_id", None)
    response = ConversationResponse.model_validate(conversation).model_copy(
        update={
            "display_name": resolved_name,
            "display_phone": format_contact_display_phone(
                conversation.contact_phone,
                contact_jid=jid,
                linked_phone=linked_phone or "",
            ),
            "last_message_preview": last_message_preview,
            "assigned_user_id": assigned_id,
            "assignee_name": assignee_name or "",
            "assignee_color": assignee_color,
            "from_ad": bool(getattr(conversation, "ad_referred_at", None) or getattr(conversation, "ad_source_id", None)),
            "ad_headline": getattr(conversation, "ad_headline", None),
            "ad_body": getattr(conversation, "ad_body", None),
            "ad_source_id": getattr(conversation, "ad_source_id", None),
        }
    )
    return response.model_dump(mode="json")


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    conversation_id: uuid.UUID
    direction: str
    source: str
    body: str
    transcript: Optional[str] = None
    status: str
    evolution_message_id: Optional[str]
    quoted_evolution_id: Optional[str] = None
    quoted_body: Optional[str] = None
    created_at: datetime


class ConversationModeUpdate(BaseModel):
    mode: str = Field(pattern="^(auto|manual)$")


class ConversationAiUpdate(BaseModel):
    ai_active: bool


class ConversationInterestUpdate(BaseModel):
    interest_status: Optional[Literal["interested", "not_interested", "paid"]] = None


class ConversationNotesUpdate(BaseModel):
    client_notes: str = Field(default="", max_length=2000)


class WhatsAppSyncResponse(BaseModel):
    status: str = "completed"
    conversations_imported: int = 0
    messages_imported: int = 0
    contacts_enriched: int = 0
    names_fixed: int = 0
    phones_fixed: int = 0
    evolution_chats: int = 0
    evolution_contacts: int = 0
    evolution_message_chats: int = 0
    profile_names_fixed: int = 0
    profile_fetched: int = 0
    message: Optional[str] = None


class WhatsAppChatsDebugResponse(BaseModel):
    generated_at: str
    timing_ms: dict[str, int]
    errors: list[str]
    session: dict
    evolution_api: dict
    evolution_db: dict
    names_lookup: dict
    app_db: dict
    sync_queue: dict
    sample_missing_names: list[dict]
    hints: list[str]


class WhatsAppSyncDebugResponse(BaseModel):
    generated_at: str
    timing_ms: dict[str, int]
    errors: list[str]
    hints: list[str]
    session: dict
    urls: dict
    webhook: dict
    messages: dict


class ConversationLiveSyncResponse(BaseModel):
    imported: int
    message_count: int
    conversation_id: uuid.UUID
    messages: list[MessageResponse]
    conversation: Optional[ConversationResponse] = None


class WhatsAppMetaTemplateCreate(BaseModel):
    """Plantilla de WhatsApp que la app crea en el WABA del negocio (permiso whatsapp_business_management)."""

    name: str = Field(..., min_length=1, max_length=512, pattern=r"^[a-z0-9_]+$")
    category: Literal["UTILITY", "MARKETING"] = "UTILITY"
    language: str = Field("es", min_length=2, max_length=10)
    body_text: str = Field(..., min_length=1, max_length=1024)


class WhatsAppMetaTemplateResponse(BaseModel):
    id: str
    name: str
    status: str
    category: str
