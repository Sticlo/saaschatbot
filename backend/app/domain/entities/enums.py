from __future__ import annotations

import enum


class UserRole(str, enum.Enum):
    OWNER = "owner"
    AGENT = "agent"
    VIEWER = "viewer"


class TenantPlan(str, enum.Enum):
    TRIAL = "trial"
    PAID = "paid"
    SUSPENDED = "suspended"


class WhatsAppStatus(str, enum.Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RESTRICTED = "restricted"
    BANNED = "banned"


class SubscriptionStatus(str, enum.Enum):
    TRIAL = "trial"
    ACTIVE = "active"
    PAST_DUE = "past_due"
    CANCELLED = "cancelled"


class ConversationMode(str, enum.Enum):
    AUTO = "auto"
    MANUAL = "manual"


class ConversationStatus(str, enum.Enum):
    ACTIVE = "active"
    EXCLUDED = "excluded"
    CLOSED = "closed"


class ConversationInterest(str, enum.Enum):
    INTERESTED = "interested"
    NOT_INTERESTED = "not_interested"
    PAID = "paid"


class AiMode(str, enum.Enum):
    """qualify: saluda, responde dudas y detecta interés. classify_only: solo etiqueta."""
    QUALIFY = "qualify"
    CLASSIFY_ONLY = "classify_only"
    FULL_REPLY = "full_reply"


class MessageDirection(str, enum.Enum):
    IN = "in"
    OUT = "out"


class MessageSource(str, enum.Enum):
    CONTACT = "contact"
    AGENT = "agent"
    BOT = "bot"
    SYSTEM = "system"
    BAIT = "bait"


class MessageStatus(str, enum.Enum):
    PENDING = "pending"
    SENT = "sent"
    DELIVERED = "delivered"
    READ = "read"
    RECEIVED = "received"
    FAILED = "failed"


class LeadStatus(str, enum.Enum):
    PENDING = "pending"
    QUEUED = "queued"
    CONTACTED = "contacted"
    EXCLUDED = "excluded"
    FAILED = "failed"


class CampaignStatus(str, enum.Enum):
    DRAFT = "draft"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"


class SendQueueStatus(str, enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    SENT = "sent"
    SKIPPED = "skipped"
    FAILED = "failed"


class PlanStatus(str, enum.Enum):
    ACTIVE = "active"
    PAST_DUE = "past_due"
    PAUSED = "paused"


class BillingCycle(str, enum.Enum):
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    ANNUAL = "annual"


class CreditTransactionType(str, enum.Enum):
    MONTHLY_RESET = "monthly_reset"
    TOPUP_PURCHASE = "topup_purchase"
    AI_USAGE = "ai_usage"
    MANUAL_ADJUSTMENT = "manual_adjustment"


class PaymentOrderConcept(str, enum.Enum):
    SUBSCRIPTION_MONTHLY = "subscription_monthly"
    SUBSCRIPTION_QUARTERLY = "subscription_quarterly"
    SUBSCRIPTION_ANNUAL = "subscription_annual"
    TOPUP_10K = "topup_10k"
    TOPUP_20K = "topup_20k"
    TOPUP_50K = "topup_50k"


class PaymentOrderStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    DECLINED = "declined"
