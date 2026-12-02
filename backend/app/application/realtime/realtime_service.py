from __future__ import annotations

import json
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.orm import object_session

from app.application.billing.tenant_service import is_placeholder_business_name
from app.domain.entities import Conversation, Message, Tenant, User
from app.infrastructure.cache.redis_client import publish_event, tenant_cache_key
from app.presentation.schemas.whatsapp import ConversationResponse, MessageResponse, serialize_conversation


def _channel(tenant_id: str) -> str:
    return tenant_cache_key(tenant_id, "events")


def _serialize_conversation(conversation: Conversation) -> dict[str, Any]:
    assignee_name = ""
    assignee_color = None
    assigned_id = getattr(conversation, "assigned_user_id", None)
    if assigned_id:
        session = object_session(conversation)
        user = session.get(User, assigned_id) if session is not None else None
        if user is not None and user.is_active:
            assignee_name = (user.full_name or "").strip()
            assignee_color = user.color
    return serialize_conversation(
        conversation,
        assignee_name=assignee_name,
        assignee_color=assignee_color,
    )


def publish_panel_event(tenant_id: str | UUID, payload: dict[str, Any]) -> None:
    publish_event(_channel(str(tenant_id)), json.dumps(payload, default=str))


def publish_message_event(
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    *,
    event_type: str,
) -> None:
    publish_panel_event(
        tenant.id,
        {
            "type": event_type,
            "conversation": _serialize_conversation(conversation),
            "message": MessageResponse.model_validate(message).model_dump(mode="json"),
        },
    )


def publish_conversation_updated(tenant_id: str | UUID, conversation: Conversation) -> None:
    publish_panel_event(
        tenant_id,
        {
            "type": "conversation.updated",
            "conversation": _serialize_conversation(conversation),
        },
    )


def publish_whatsapp_status(
    tenant_id: str | UUID,
    *,
    status: str,
    qr_base64: Optional[str] = None,
    phone_number: Optional[str] = None,
    pairing_code: Optional[str] = None,
    link_error: Optional[str] = None,
) -> None:
    publish_panel_event(
        tenant_id,
        {
            "type": "whatsapp.status",
            "status": status,
            "qr_base64": qr_base64,
            "phone_number": phone_number,
            "pairing_code": pairing_code,
            "link_error": link_error,
        },
    )


def publish_tenant_settings(tenant: Tenant) -> None:
    publish_panel_event(
        tenant.id,
        {
            "type": "tenant.settings",
            "business_name": tenant.business_name,
            "business_name_is_placeholder": is_placeholder_business_name(tenant.business_name),
            "ai_global_enabled": tenant.ai_global_enabled,
            "ai_autostart_pending": bool(tenant.ai_autostart_pending),
            "whatsapp_status": tenant.whatsapp_status,
        },
    )
