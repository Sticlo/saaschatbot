from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class BillingConfigResponse(BaseModel):
    enabled: bool
    public_key: Optional[str] = None
    sandbox: bool = False
    sync_enabled: bool = False
    auto_renew_enabled: bool = False
    api_base: Optional[str] = None
    provider: str = "wompi"


class CheckoutCreateRequest(BaseModel):
    plan_slug: str = Field(min_length=2, max_length=40)


class CheckoutCreateResponse(BaseModel):
    reference: str
    amount_in_cents: int
    currency: str
    public_key: str
    integrity_signature: str
    redirect_url: str
    plan_slug: str
    plan_name: str
    customer_email: str
    customer_name: str
    provider: str = "wompi"
    amount_cop: Optional[int] = None
    description: Optional[str] = None


class CheckoutStatusResponse(BaseModel):
    reference: str
    status: str
    plan_slug: Optional[str] = None
    plan_name: Optional[str] = None
    paid_at: Optional[datetime] = None
    wompi_transaction_id: Optional[str] = None
    failure_reason: Optional[str] = None


class CheckoutSyncRequest(BaseModel):
    transaction_id: str = Field(default="", max_length=64)


class WompiTermsResponse(BaseModel):
    acceptance_permalink: str
    personal_data_permalink: str


class PaymentMethodRequest(BaseModel):
    type: str = Field(pattern="^(CARD|NEQUI)$")
    token: str = Field(min_length=8, max_length=200)
    accept_auto_renew: bool = False
    accept_wompi_terms: bool = False
    plan_slug: Optional[str] = Field(default=None, max_length=40)
    brand: Optional[str] = Field(default=None, max_length=30)
    last_four: Optional[str] = Field(default=None, max_length=4)
    phone_last_four: Optional[str] = Field(default=None, max_length=4)


class PaymentMethodResponse(BaseModel):
    auto_renew: bool
    payment_method_label: Optional[str] = None
    charge: Optional[CheckoutStatusResponse] = None
    charge_error: Optional[str] = None


class CancelSubscriptionRequest(BaseModel):
    reason: str = Field(min_length=2, max_length=40)
    feedback: str = Field(default="", max_length=500)


class CreditTransactionItem(BaseModel):
    id: str
    type: str
    amount: int
    balance_after: Optional[int] = None
    description: str
    created_at: datetime


class TopupPackageItem(BaseModel):
    concept: str
    label: str
    amount_cop: int
    credits_to_add: int
    badge: Optional[str] = None


class CreditSummaryResponse(BaseModel):
    plan_status: str
    billing_cycle: str
    current_period_end: Optional[datetime] = None
    credits_reset_at: Optional[datetime] = None
    plan_credits: int
    plan_credits_limit: int
    topup_credits: int
    total_credits: int
    alert_80_sent: bool
    enforce_credits: bool
    low_balance: bool
    exhausted: bool
    usage_last_30d: int
    packages: list[TopupPackageItem] = Field(default_factory=list)
    transactions: list[CreditTransactionItem] = Field(default_factory=list)


class PaymentOrderCreateRequest(BaseModel):
    concept: str = Field(min_length=3, max_length=40)
    plan_slug: Optional[str] = Field(default=None, max_length=40)


class PaymentOrderCreateResponse(BaseModel):
    reference: str
    concept: str
    label: str
    amount_cop: int
    amount_in_cents: int
    credits_to_add: int
    currency: str
    public_key: str
    integrity_signature: str
    redirect_url: str
    customer_email: str
    customer_name: str
    provider: str = "wompi"
    description: Optional[str] = None


class PaymentOrderStatusResponse(BaseModel):
    reference: str
    concept: str
    amount_cop: int
    credits_to_add: int
    status: str
    gateway_tx_id: Optional[str] = None
    paid_at: Optional[datetime] = None
    failure_reason: Optional[str] = None


class BoldReconcileResponse(BaseModel):
    activated: bool
    checkout: Optional[CheckoutStatusResponse] = None
    order: Optional[PaymentOrderStatusResponse] = None
