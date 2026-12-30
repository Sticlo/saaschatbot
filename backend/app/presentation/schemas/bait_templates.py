from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

# Respuestas de «Tu negocio»: van completas en cada respuesta de la IA.
BUSINESS_ANSWER_MAX = 10000


class BaitButtonInput(BaseModel):
    label: str = Field(min_length=1, max_length=40)
    value: str = Field(default="", max_length=120)


class BaitButtonResponse(BaseModel):
    type: str = "reply"
    label: str
    value: str


class BaitTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=2000)
    image_path: Optional[str] = Field(default=None, max_length=512)
    buttons: list[BaitButtonInput] = Field(default_factory=list, max_length=3)
    button_title: Optional[str] = Field(default=None, max_length=120)
    button_footer: Optional[str] = Field(default=None, max_length=255)
    is_default: bool = False


class BaitTemplateUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    text: Optional[str] = Field(default=None, min_length=1, max_length=2000)
    image_path: Optional[str] = Field(default=None, max_length=512)
    clear_image: bool = False
    buttons: Optional[list[BaitButtonInput]] = None
    button_title: Optional[str] = Field(default=None, max_length=120)
    button_footer: Optional[str] = Field(default=None, max_length=255)
    is_default: Optional[bool] = None


class BaitTemplateResponse(BaseModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    name: str
    text: str
    image_path: Optional[str]
    image_url: Optional[str] = None
    buttons: Optional[list[BaitButtonResponse]]
    button_title: Optional[str]
    button_footer: Optional[str]
    is_default: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class BaitTemplatePreviewRequest(BaseModel):
    contact_name: str = Field(default="María", max_length=120)


class BaitTemplatePreviewResponse(BaseModel):
    text: str
    image_path: Optional[str]
    image_url: Optional[str] = None
    buttons: list[BaitButtonResponse]
    button_title: Optional[str]
    button_footer: Optional[str]


class GenerateBaitTemplateRequest(BaseModel):
    tone: str = Field(default="", max_length=120)


class GenerateBaitTemplateResponse(BaseModel):
    text: str
    buttons: list[BaitButtonResponse]
    button_title: Optional[str]
    button_footer: Optional[str]


class AssetUploadResponse(BaseModel):
    image_path: str
    image_url: str


class BusinessProfileUpdate(BaseModel):
    business_name: Optional[str] = Field(default=None, max_length=255)
    industry: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    products_services: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    target_customer: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    price_range: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    location_hours: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    tone: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    restrictions: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    payment_methods: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    delivery_info: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    promotions: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    seasonal_rules: Optional[str] = Field(default=None, max_length=BUSINESS_ANSWER_MAX)
    maps_prospect_business: Optional[str] = Field(default=None, max_length=2000)
    maps_prospect_city: Optional[str] = Field(default=None, max_length=120)
    ai_system_prompt: Optional[str] = Field(default=None, max_length=4000)
    bait_message_template: Optional[str] = Field(default=None, max_length=2000)


class BusinessProfileResponse(BaseModel):
    business_name: str
    business_name_is_placeholder: bool = False
    industry: Optional[str] = None
    products_services: Optional[str] = None
    target_customer: Optional[str] = None
    price_range: Optional[str] = None
    location_hours: Optional[str] = None
    tone: Optional[str] = None
    restrictions: Optional[str] = None
    payment_methods: Optional[str] = None
    delivery_info: Optional[str] = None
    promotions: Optional[str] = None
    seasonal_rules: Optional[str] = None
    maps_prospect_business: Optional[str] = None
    maps_prospect_city: Optional[str] = None
    ai_system_prompt: Optional[str] = None
    bait_message_template: Optional[str] = None
    ai_summary: list[str] = Field(default_factory=list)
    readiness: Optional[dict] = None
    tips: list[dict] = Field(default_factory=list)


class TryAiTurn(BaseModel):
    from_: str = Field(alias="from", pattern="^(client|ai)$")
    text: str = Field(max_length=1000)


class TryAiRequest(BaseModel):
    turns: list[TryAiTurn] = Field(min_length=1, max_length=20)
    sent_flows: list[str] = Field(default_factory=list, max_length=20)
    sent_files: list[str] = Field(default_factory=list, max_length=40)


class TryAiResponse(BaseModel):
    reply: str
    photos: list[str] = Field(default_factory=list)
    attachment: Optional[dict] = None
    notes: list[str] = Field(default_factory=list)
    flow_id: Optional[str] = None
    flow: list[dict] = Field(default_factory=list)
    heard: str = ""
