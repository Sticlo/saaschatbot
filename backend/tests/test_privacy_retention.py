from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timedelta, timezone

from app.application.messaging import media_cache
from app.application.privacy.retention_service import (
    anonymize_closed_accounts,
    delete_conversation_data,
    purge_expired_chat_media,
)
from app.domain.entities import Conversation, Message, Subscription, Tenant, User
from app.domain.entities.enums import ConversationMode, MessageDirection, MessageSource, SubscriptionStatus
from tests.conftest import DATABASE_URL, make_wa_tenant, requires_db
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@requires_db
def test_retention_sweep_returns_the_database_connection():
    from app.application.billing.subscription_sweeper import sweep_billing_and_retention
    from app.infrastructure.persistence.database import engine

    before = engine.pool.checkedout()
    sweep_billing_and_retention()
    assert engine.pool.checkedout() == before


def test_purge_expired_chat_media(tmp_path, monkeypatch):
    monkeypatch.setattr(media_cache, "_MEDIA_ROOT", tmp_path)
    old = tmp_path / "tenant" / "old.ogg"
    fresh = tmp_path / "tenant" / "fresh.ogg"
    old.parent.mkdir()
    old.write_bytes(b"old")
    fresh.write_bytes(b"new")
    old_time = time.time() - 91 * 86400
    os.utime(old, (old_time, old_time))

    assert purge_expired_chat_media() == 1
    assert not old.exists()
    assert fresh.exists()


@requires_db
def test_delete_conversation_stays_inside_tenant():
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    db = Session()
    try:
        tenant_a, session_a = make_wa_tenant(db, label="DelA")
        tenant_b, session_b = make_wa_tenant(db, label="DelB")
        conv_a = Conversation(
            tenant_id=tenant_a.id,
            contact_phone="+573001110001",
            contact_name="Cliente A",
            mode=ConversationMode.AUTO.value,
            ai_active=True,
            unread_count=0,
            whatsapp_connection_id=session_a.active_connection_id,
        )
        conv_b = Conversation(
            tenant_id=tenant_b.id,
            contact_phone="+573001110002",
            contact_name="Cliente B",
            mode=ConversationMode.AUTO.value,
            ai_active=True,
            unread_count=0,
            whatsapp_connection_id=session_b.active_connection_id,
        )
        db.add_all([conv_a, conv_b])
        db.flush()
        db.add(
            Message(
                tenant_id=tenant_a.id,
                conversation_id=conv_a.id,
                direction=MessageDirection.IN.value,
                source=MessageSource.CONTACT.value,
                body="hola",
                status="received",
            )
        )
        db.commit()

        assert delete_conversation_data(db, tenant_id=tenant_b.id, conversation_id=conv_a.id) is False
        assert db.get(Conversation, conv_a.id) is not None
        assert delete_conversation_data(db, tenant_id=tenant_a.id, conversation_id=conv_a.id) is True
        db.commit()
        assert db.get(Conversation, conv_a.id) is None
        assert db.get(Conversation, conv_b.id) is not None
    finally:
        db.close()
        engine.dispose()


@requires_db
def test_closed_account_waits_thirty_days_before_anonymizing():
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    db = Session()
    try:
        from app.domain.entities import Plan

        tenant, _session = make_wa_tenant(db, label="CloseMe")
        tenant = db.get(Tenant, tenant.id)
        plan = db.query(Plan).first()
        if plan is None:
            plan = Plan(slug=f"t-{uuid.uuid4().hex[:8]}", name="Test", price_cop=0, price_usd_cents=0)
            db.add(plan)
            db.flush()
        user = User(
            tenant_id=tenant.id,
            email=f"close-{uuid.uuid4().hex[:8]}@test.com",
            full_name="Dueña",
            hashed_password="x",
        )
        sub = Subscription(tenant_id=tenant.id, plan_id=plan.id, status=SubscriptionStatus.CANCELLED.value)
        db.add_all([user, sub])
        db.flush()
        now = datetime.now(timezone.utc)
        sub.status = SubscriptionStatus.CANCELLED.value
        sub.cancelled_at = now - timedelta(days=10)
        sub.current_period_end = now - timedelta(days=10)
        db.commit()

        anonymize_closed_accounts(db, now=now)
        db.refresh(tenant)
        assert tenant.is_active is True

        sub.cancelled_at = now - timedelta(days=31)
        sub.current_period_end = now - timedelta(days=31)
        db.commit()
        anonymize_closed_accounts(db, now=now)
        db.refresh(tenant)
        db.refresh(user)
        assert tenant.is_active is False
        assert tenant.business_name == "Cuenta eliminada"
        assert user.email.endswith("@anon.invalid")
    finally:
        db.close()
        engine.dispose()
