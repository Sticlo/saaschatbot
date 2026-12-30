from __future__ import annotations

import hashlib
import logging
import random
import time
import uuid
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session, object_session

from app.application.ai.ai_appointment_service import (
    BOOKING_HANDOFF_MESSAGE,
    BookingContext,
    already_booked,
    assigned_staff_note,
    available_options_message,
    claims_booking,
    confirm_slot_message,
    denies_own_booking,
    detect_scheduling_interest,
    detect_slot_confirmation,
    infer_claimed_booking,
    nearest_slots,
    own_booking_message,
    pending_promise_note,
    promises_follow_up,
    without_wait_promise,
    requested_dates,
    requested_slot_note,
    requested_staff,
    slot_taken_message,
    stall_correction,
    stalls_on_agenda,
    try_cancel_booking,
    try_create_booking,
    try_move_booking,
)
from app.application.ai.ai_auto_enable_service import (
    is_whatsapp_business_greeting,
    owner_messages,
    owner_wrote_in_chat,
)
from app.application.ai.ai_classifier_service import classify_inbound_message, is_personal_chat
from app.application.ai.ai_answer_rules_service import answer_rules_block
from app.application.ai.ai_knowledge_service import learned_answers_block, record_missing_info
from app.application.ai.ai_memory_service import notes_of, notes_prompt_block, remember, returning_block
from app.application.ai.ai_conversation_service import generate_qualify_reply, generate_reply
from app.application.ai.ai_mode_service import is_classify_only, is_qualify_mode, resolve_ai_mode
from app.application.ai.ai_qualify_service import (
    detect_closing_intent,
    detect_interest_signal,
    detect_purchase_intent,
    handoff_reply,
    payment_methods_of,
)
from app.application.ai.ai_flow_service import FlowPlan, plan_for_conversation
from app.application.ai.ai_shortcut_service import (
    STAGE_CHATTING,
    STAGE_CLOSING,
    STAGE_INTERESTED,
    STAGE_RANK,
    AiGeneratedReply,
    OrderSummary,
    annotate_sent_shortcuts,
    asks_to_resend,
    attach_promised_media,
    resolve_document_resend,
    flow_document_shortcuts,
    without_copied_file_marker,
    send_reply_with_shortcut,
    wants_photos_again,
    without_internal_refs,
)
from app.application.appointments.appointment_service import (
    BOGOTA,
    collect_upcoming_free_slots,
    describe_appointment,
    relink_orphan_appointments,
    staff_label,
    upcoming_appointments_for_conversation,
)
from app.application.ai.ai_usage_service import (
    check_daily_classify_quota,
    check_daily_reply_quota,
    increment_daily_classify_count,
    increment_daily_reply_count,
)
from app.application.billing.credit_service import (
    MULTIMODAL_CREDIT_COST,
    TEXT_CREDIT_COST,
    can_process_ai,
    confirm_reserved_credits,
    credit_reservation_open,
    handle_credits_exhausted,
    refund_reserved_credits,
    reserve_credits,
)
from app.application.billing.tenant_profile_service import get_or_create_tenant_profile
from app.application.platform.incidents import record_incident
from app.application.platform.tenant_overrides import feature_allowed
from app.application.ai.ai_transcription_service import (
    can_transcribe,
    ensure_transcript,
    is_image,
    is_voice_note,
)
from app.application.messaging.message_service import (
    _detect_media_type_from_body,
    is_reaction_only,
    media_caption,
    text_for_ai,
)
from app.application.outbound.outbound_dedup_service import mark_phone_excluded
from app.application.outbound.quick_shortcut_service import get_shortcuts
from app.application.orders.order_service import orders_prompt_block, record_ai_order
from app.application.products.product_service import StockChange, list_products, reserve_order_stock
from app.application.realtime.realtime_service import publish_conversation_updated, publish_panel_event
from app.application.whatsapp.whatsapp_service import send_text_message, start_typing
from app.config import settings
from app.infrastructure.cache.redis_client import get_redis
from app.domain.entities import Conversation, Exclusion, Message, Product, Tenant, TenantProfile, WhatsAppSession
from app.domain.entities.enums import (
    ConversationInterest,
    ConversationMode,
    ConversationStatus,
    MessageDirection,
    MessageSource,
)
from app.infrastructure.ai import gemini_client
from app.infrastructure.ai.deepseek_client import DeepSeekError

log = logging.getLogger(__name__)

OPT_OUT_REPLY = (
    "Entendido, no te escribiremos más. Disculpa la molestia. "
    "Si en algún momento cambias de opinión, aquí estaremos."
)
NO_INTEREST_REPLY = (
    "Perfecto, gracias por avisar. Que tengas un excelente día. "
    "Si más adelante te interesa, con gusto te ayudamos."
)

# Si la IA no responde, el cliente no debe notarlo: primero reintentos en silencio, al segundo
# fallo un «ya te confirmo» como lo diría una persona, y si sigue caída el chat pasa al dueño
# como cualquier traspaso a humano.
OUTAGE_RETRY_DELAYS_SECONDS = (20, 60, 180)
# WhatsApp reconectando: la respuesta ya está lista, se reintenta el envío sin dejar el chat mudo.
CONNECTING_RETRY_DELAYS_SECONDS = (15, 30, 60, 120)
OUTAGE_STATE_TTL_SECONDS = 3600
HOLDING_REPLY_COOLDOWN_SECONDS = 15 * 60
OWNER_HANDOFF_ALERT_COOLDOWN_SECONDS = 30 * 60
WIN_BACK_TTL_SECONDS = 30 * 24 * 3600
WIN_BACK_BLOCK = """

El cliente acaba de decir que no (o que no por ahora). Este es tu ÚNICO intento: corto, cálido y sin rogar.
Valida su decisión en pocas palabras y, con UNA pregunta, descubre qué lo frena (precio, fecha, confianza,
consultarlo con alguien, otra opción) o hazle caer en cuenta de lo que gana, ofreciéndole la alternativa del
negocio que más le sirva (opción más económica, apartarlo, pagar por partes si el negocio lo maneja).
Si su no es claro y definitivo (ya compró, no lo necesita), solo agradécele y déjale la puerta abierta."""
SEND_RETRY_DELAY_SECONDS = 30
HANDOFF_MARKER_TTL_SECONDS = 30 * 24 * 3600
# Chat pasado a una persona: si nadie le contesta al cliente en este tiempo, la IA lo retoma.
HANDOFF_RESCUE_SECONDS = 5 * 60
HANDOFF_WAIT_TTL_SECONDS = 24 * 3600
AI_ENABLED_MARKER_TTL_SECONDS = 90 * 24 * 3600
# La IA le dijo al cliente que el negocio le confirma: si el dueño no le escribe, se le recuerda.
OWNER_CONFIRM_REMINDER_SECONDS = (5 * 60, 30 * 60)
CLOSING_ALERT_COOLDOWN_SECONDS = 6 * 3600
CHOSEN_ALERT_COOLDOWN_SECONDS = 12 * 3600
ORDER_ALERT_TTL_SECONDS = 12 * 3600
BOOKING_TIP = (
    "\n\n💡 Te pidió una cita. Si activas «La IA agenda citas sola» en la sección Citas del panel, "
    "la IA revisa tus horarios libres y agenda sin preguntarte."
)
BOOKING_DAYS_AHEAD = 14
PERSONAL_CHECK_MESSAGES = 14
PERSONAL_VERDICT_TTL_SECONDS = 30 * 24 * 3600
BUSINESS_VERDICT_TTL_SECONDS = 24 * 3600
BOOKING_DATE_LOOKBACK = 16  # últimos mensajes (cliente e IA) donde buscamos fechas de las que se habló
CLIENT_TURN_MAX_MESSAGES = 15
HOLDING_REPLIES_FIRST_CONTACT = (
    "¡Hola! 😊 Gracias por escribirnos. Dame un momentico y ya te ayudo.",
    "¡Hola! Qué gusto saludarte 😊 Dame un momentico y te cuento.",
)
HOLDING_REPLIES = (
    "Dame un momentico y te confirmo 🙌",
    "Ya te confirmo, dame un momentico 😊",
    "Un momentico y te cuento 🙌",
)
OUTAGE_HANDOFF_REPLY = "Le paso tu mensaje a alguien del equipo para que te responda personalmente 🙌"
UNREADABLE_AUDIO_REPLY = "No logré escuchar bien tu audio 🙈 ¿Me lo escribes porfa?"
UNREADABLE_IMAGE_REPLY = "No me cargó bien la imagen 🙈 ¿Me cuentas qué estás buscando?"


def ai_allowed_in_chat(tenant: Tenant, conversation: Conversation) -> bool:
    return bool(tenant.ai_global_enabled or conversation.ai_override_global)


def ai_block_reason(tenant: Tenant, conversation: Conversation) -> Optional[str]:
    if not tenant.is_active:
        return "Empresa suspendida"
    if not feature_allowed(tenant, "ai_replies"):
        return "IA pausada por soporte de Omitel"
    if not ai_allowed_in_chat(tenant, conversation):
        return "IA global apagada en el panel"
    if not conversation.ai_active:
        return "IA desactivada en este chat"
    if conversation.mode != ConversationMode.AUTO.value:
        return "Modo manual activo en este chat"
    if conversation.status == ConversationStatus.EXCLUDED.value:
        return "Contacto excluido"
    return None


def should_ai_respond(tenant: Tenant, conversation: Conversation) -> bool:
    return ai_block_reason(tenant, conversation) is None


def is_respondable_text(body: str) -> bool:
    text = (body or "").strip()
    if not text:
        return False
    if _detect_media_type_from_body(text) or is_reaction_only(text):
        return False
    return True


def _detect_interest(category: str, body: str) -> Optional[str]:
    """La categoría «interesado» del clasificador es el default de cualquier charla;
    solo la intención de compra cuenta como interés real."""
    if category == "no_interesado":
        return ConversationInterest.NOT_INTERESTED.value
    if detect_purchase_intent(body):
        return ConversationInterest.INTERESTED.value
    return None


def _handoff_key(conversation_id: uuid.UUID) -> str:
    return f"ai:handed_off:{conversation_id}"


def _was_handed_off(conversation_id: uuid.UUID) -> bool:
    """Si la IA ya entregó el chat y el agente la volvió a activar, no se despide otra vez."""
    try:
        return bool(get_redis().exists(_handoff_key(conversation_id)))
    except Exception:
        return False


def _mark_handed_off(conversation_id: uuid.UUID) -> None:
    try:
        get_redis().set(_handoff_key(conversation_id), "1", ex=HANDOFF_MARKER_TTL_SECONDS)
    except Exception:
        log.warning("No se pudo marcar traspaso conv=%s", conversation_id)


def _first_no(conversation_id: uuid.UUID) -> bool:
    """El primer «no, gracias» merece un intento de la IA; el segundo se respeta y ella se aparta."""
    try:
        return bool(get_redis().set(f"ai:win_back:{conversation_id}", "1", nx=True, ex=WIN_BACK_TTL_SECONDS))
    except Exception:
        return False


def _awaiting_key(conversation_id: uuid.UUID) -> str:
    return f"ai:awaiting_human:{conversation_id}"


def _schedule_rescue(
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    *,
    delay_seconds: float = HANDOFF_RESCUE_SECONDS,
) -> None:
    from app.application.ai.ai_queue_service import JOB_RESCUE, schedule_ai_retry

    try:
        schedule_ai_retry(tenant_id, conversation_id, message_id, delay_seconds=delay_seconds, kind=JOB_RESCUE)
    except Exception:
        log.warning("No se pudo programar el rescate del chat conv=%s", conversation_id)


def _await_human(tenant_id: uuid.UUID, conversation_id: uuid.UUID, message_id: uuid.UUID) -> None:
    """El chat pasó a una persona. Si nadie le responde al cliente, la IA lo retoma."""
    try:
        get_redis().set(_awaiting_key(conversation_id), str(time.time()), ex=HANDOFF_WAIT_TTL_SECONDS)
    except Exception:
        log.warning("No se pudo marcar el chat como esperando a una persona conv=%s", conversation_id)
        return
    _schedule_rescue(tenant_id, conversation_id, message_id)


def _mark_awaiting_owner(tenant_id: uuid.UUID, conversation_id: uuid.UUID, message_id: uuid.UUID) -> None:
    """Venta lista y la IA sigue atendiendo: desde ahora, si el dueño escribe, la IA se aparta.
    Al cliente se le dijo que el negocio le confirma: si el dueño no aparece, se le insiste."""
    try:
        marked = get_redis().set(
            _awaiting_key(conversation_id), str(time.time()), ex=HANDOFF_WAIT_TTL_SECONDS, nx=True
        )
    except Exception:
        log.warning("No se pudo marcar el chat como esperando al dueño conv=%s", conversation_id)
        return
    if marked:
        for delay in OWNER_CONFIRM_REMINDER_SECONDS:
            _schedule_rescue(tenant_id, conversation_id, message_id, delay_seconds=delay)


def _ai_enabled_key(conversation_id: uuid.UUID) -> str:
    return f"ai:enabled_by_owner:{conversation_id}"


def mark_ai_enabled_by_owner(conversation_id: uuid.UUID) -> None:
    """El dueño prendió la IA de este chat a mano: lo que él escribió antes no la aparta."""
    try:
        get_redis().set(_ai_enabled_key(conversation_id), str(time.time()), ex=AI_ENABLED_MARKER_TTL_SECONDS)
    except Exception:
        log.warning("No se pudo marcar la IA como activada por el dueño conv=%s", conversation_id)


def _ai_enabled_by_owner_at(conversation_id: uuid.UUID) -> Optional[datetime]:
    try:
        raw = get_redis().get(_ai_enabled_key(conversation_id))
    except Exception:
        return None
    if not raw:
        return None
    try:
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def _meaningful_owner_messages(db: Session, conversation_id: uuid.UUID):
    """Lo que el dueño escribió de verdad. Un «H» o «ok» suelto (eco del celular al abrir el
    chat) no cuenta: si contara, la IA se aparta y el cliente se queda colgado.
    El saludo automático de WhatsApp Business ya se descarta en owner_messages."""
    return owner_messages(db, conversation_id).filter(func.length(func.trim(Message.body)) > 3)


def _owner_is_talking(db: Session, conversation: Conversation) -> bool:
    """El dueño escribió en el chat y la IA no ha hablado desde entonces (ni él la prendió después)."""
    since = _awaiting_human_since(conversation.id)
    if since is not None and db.query(
        _meaningful_owner_messages(db, conversation.id).filter(Message.created_at >= since).exists()
    ).scalar():
        return True
    last_bot = (
        db.query(func.max(Message.created_at))
        .filter(
            Message.conversation_id == conversation.id,
            Message.direction == MessageDirection.OUT.value,
            Message.source == MessageSource.BOT.value,
        )
        .scalar()
    )
    floor = max(
        (t for t in (last_bot, _ai_enabled_by_owner_at(conversation.id)) if t is not None),
        default=None,
    )
    query = _meaningful_owner_messages(db, conversation.id)
    if floor is not None:
        query = query.filter(Message.created_at > floor)
    return db.query(query.exists()).scalar()


def _owner_took_over(db: Session, *, tenant: Tenant, conversation: Conversation) -> bool:
    """Antes: mensaje del celular → manual. Ahora solo el panel pasa a manual
    (enviar desde la app, reclamar chat o interruptor de modo)."""
    return False


def _personal_key(conversation_id: uuid.UUID) -> str:
    return f"ai:personal_chat:{conversation_id}"


def _personal_verdict(conversation_id: uuid.UUID) -> Optional[tuple[bool, float]]:
    try:
        raw = _redis_text(get_redis().get(_personal_key(conversation_id)))
        verdict, at = (raw or "").split(":", 1)
        return verdict == "personal", float(at)
    except Exception:
        return None


def _is_personal_chat(db: Session, *, tenant: Tenant, conversation: Conversation) -> bool:
    """Novia, mamá, amigos: el dueño les escribe desde el número del negocio y la IA no se mete.
    Si el dueño la prende otra vez después de que se apartó, manda él."""
    if not owner_wrote_in_chat(db, conversation.id):
        return False
    cached = _personal_verdict(conversation.id)
    if cached is not None:
        personal, at = cached
        enabled_at = _ai_enabled_by_owner_at(conversation.id)
        if personal and enabled_at is not None and enabled_at.timestamp() > at:
            return False
        return personal
    rows = (
        db.query(Message)
        .filter(Message.conversation_id == conversation.id)
        .order_by(Message.created_at.desc())
        .limit(PERSONAL_CHECK_MESSAGES)
        .all()
    )
    lines = [(m.source, text_for_ai(m)) for m in reversed(rows) if not _detect_media_type_from_body(m.body or "")]
    personal = is_personal_chat(lines, business_name=tenant.business_name)
    try:
        get_redis().set(
            _personal_key(conversation.id),
            f"{'personal' if personal else 'business'}:{time.time()}",
            ex=PERSONAL_VERDICT_TTL_SECONDS if personal else BUSINESS_VERDICT_TTL_SECONDS,
        )
    except Exception:
        pass
    return personal


def _step_aside_from_personal_chat(db: Session, *, tenant: Tenant, conversation: Conversation) -> bool:
    if not _is_personal_chat(db, tenant=tenant, conversation=conversation):
        return False
    conversation.ai_active = False
    conversation.mode = ConversationMode.MANUAL.value
    clear_awaiting_human(conversation.id)
    db.flush()
    publish_conversation_updated(tenant.id, conversation)
    log.info("Chat personal del dueño: la IA se aparta conv=%s", conversation.id)
    return True


def _skip_like_a_person(db: Session, *, tenant: Tenant, conversation: Conversation, message: Message) -> bool:
    """Lo que una persona no haría: seguirle la charla a otro bot, contestar sin parar en un mismo
    chat o devolver cada «gracias, igualmente» de una despedida."""
    from app.application.ai.ai_human_service import (
        Turn,
        chat_cap_reason,
        is_endless_goodbye,
        other_side_bot_reason,
    )

    rows = (
        db.query(Message)
        .filter(Message.conversation_id == conversation.id)
        .order_by(Message.created_at.desc())
        .limit(30)
        .all()
    )
    rows.reverse()
    turns = [
        Turn(
            inbound=m.direction == MessageDirection.IN.value,
            body=text_for_ai(m),
            at=m.created_at,
        )
        for m in rows
        if not (m.direction == MessageDirection.IN.value and _is_ai_noise(m))
    ]
    reason = other_side_bot_reason(turns)
    if reason is None:
        bot_times = [
            at
            for (at,) in db.query(Message.created_at)
            .filter(
                Message.conversation_id == conversation.id,
                Message.direction == MessageDirection.OUT.value,
                Message.source == MessageSource.BOT.value,
                Message.created_at >= datetime.now(timezone.utc) - timedelta(days=1),
            )
            .all()
        ]
        reason = chat_cap_reason(bot_times)
    if reason:
        _step_aside_from_bot(db, tenant=tenant, conversation=conversation, reason=reason)
        return True

    last_out = next((t for t in reversed(turns) if not t.inbound), None)
    if last_out is not None and is_endless_goodbye(last_out.body, _turn_text(message)):
        log.info("IA skip conv=%s: solo devuelve la despedida", conversation.id)
        return True
    return False


def _step_aside_from_bot(db: Session, *, tenant: Tenant, conversation: Conversation, reason: str) -> None:
    from app.application.conversations.interest_alert_service import alert_phones, send_alerts

    conversation.ai_active = False
    conversation.mode = ConversationMode.MANUAL.value
    latest_in = (
        db.query(Message)
        .filter(
            Message.conversation_id == conversation.id,
            Message.direction == MessageDirection.IN.value,
        )
        .order_by(Message.created_at.desc())
        .first()
    )
    # Un tope de mensajes no puede dejar al cliente colgado: si nadie retoma, la IA vuelve.
    if latest_in is not None:
        _await_human(tenant.id, conversation.id, latest_in.id)
    else:
        clear_awaiting_human(conversation.id)
    db.flush()
    publish_conversation_updated(tenant.id, conversation)
    label = _contact_label(conversation)
    log.warning("IA se aparta conv=%s: %s", conversation.id, reason)
    publish_panel_event(
        tenant.id,
        {
            "type": "ai.handoff",
            "conversation_id": str(conversation.id),
            "message": f"La IA dejó de responder este chat: {reason}. Revísalo tú.",
        },
    )
    record_incident(
        tenant.id,
        "system.ai_stepped_aside",
        f"La IA dejó de responder el chat de {label}: {reason}",
        details={"conversation_id": str(conversation.id), "reason": reason},
        throttle_scope=str(conversation.id),
    )
    phones = alert_phones(tenant.profile)
    session = tenant.whatsapp_session
    if not phones or session is None:
        return
    try:
        if not get_redis().set(f"ai:stepped_aside_alert:{conversation.id}", "1", nx=True, ex=24 * 3600):
            return
    except Exception:
        return
    send_alerts(
        session,
        phones,
        f"🤖 *{tenant.business_name}*: la IA dejó de responderle a {label} porque {reason}. "
        f"Revisa el chat por si es un cliente real:\n\n{_chat_link(conversation)}",
    )


def _awaiting_human_since(conversation_id: uuid.UUID) -> Optional[datetime]:
    try:
        raw = get_redis().get(_awaiting_key(conversation_id))
    except Exception:
        return None
    if not raw:
        return None
    try:
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def clear_awaiting_human(conversation_id: uuid.UUID) -> None:
    """El dueño tomó una decisión sobre el chat: la IA no lo retoma por su cuenta."""
    try:
        get_redis().delete(_awaiting_key(conversation_id))
    except Exception:
        pass


def pause_ai_for_human(conversation: Conversation, *, reason: str = "human") -> bool:
    """Una asesora tomó el chat: modo manual + IA apagada para no hablar encima ni cruzar envíos.

    No hace commit. Devuelve True si cambió algo. Quien llame debe publicar el update al panel.
    """
    changed = False
    if conversation.mode != ConversationMode.MANUAL.value:
        conversation.mode = ConversationMode.MANUAL.value
        changed = True
    if conversation.ai_active:
        conversation.ai_active = False
        changed = True
    if conversation.ai_override_global:
        conversation.ai_override_global = False
        changed = True
    if not conversation.ai_set_by_agent:
        conversation.ai_set_by_agent = True
        changed = True
    if changed:
        clear_awaiting_human(conversation.id)
        log.info("IA pausada por %s conv=%s", reason, conversation.id)
    return changed


def pause_ai_on_phone_outbound(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    body: str,
) -> bool:
    """No-op: escribir desde el celular ya no pasa el chat a manual.
    Solo la app (panel) cambia a manual: enviar mensaje, reclamar o el interruptor."""
    return False


def schedule_rescue_if_awaiting(
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    *,
    conversation: Optional[Conversation] = None,
) -> bool:
    """El cliente volvió a escribir en un chat que una persona debía atender (p. ej. la IA
    pasó el caso al equipo). Si un humano ya intervino a propósito (panel/celular), no
    rearma rescate: ese chat se queda manual hasta que reactiven la IA."""
    if conversation is not None and conversation.ai_set_by_agent:
        return False
    if _awaiting_human_since(conversation_id) is not None:
        _schedule_rescue(tenant_id, conversation_id, message_id)
        return True
    return False


def _remind_owner_of_waiting_client(tenant: Tenant, conversation: Conversation, *, resumed: bool) -> None:
    from app.application.conversations.interest_alert_service import alert_phones, send_alerts

    phones = alert_phones(tenant.profile)
    session = tenant.whatsapp_session
    if not phones or session is None:
        return
    try:
        key = f"ai:rescue_alert:{conversation.id}:{'resumed' if resumed else 'waiting'}"
        if not get_redis().set(key, "1", nx=True, ex=HANDOFF_WAIT_TTL_SECONDS):
            return
    except Exception:
        return
    minutes = HANDOFF_RESCUE_SECONDS // 60
    if resumed:
        text = (
            f"⏰ *{tenant.business_name}*: nadie le respondió a {_contact_label(conversation)} en "
            f"{minutes} min, así que la IA retomó el chat para que no se enfríe.\n\n"
            f"Si prefieres atenderlo tú, apaga la IA en ese chat.\n{_chat_link(conversation)}"
        )
    else:
        text = (
            f"⏰ *{tenant.business_name}*: {_contact_label(conversation)} lleva {minutes} min "
            f"esperando respuesta.\n\n{_chat_link(conversation)}"
        )
    if not send_alerts(session, phones, text):
        log.warning("No se pudo recordar al dueño el chat en espera conv=%s", conversation.id)


def _remind_owner_to_confirm(tenant: Tenant, conversation: Conversation, *, since: datetime) -> None:
    from app.application.conversations.interest_alert_service import alert_phones, send_alerts

    phones = alert_phones(tenant.profile)
    session = tenant.whatsapp_session
    if not phones or session is None:
        return
    minutes = max(1, int((datetime.now(timezone.utc) - since).total_seconds() // 60))
    bucket = "late" if minutes >= OWNER_CONFIRM_REMINDER_SECONDS[-1] // 60 else "early"
    try:
        key = f"ai:confirm_reminder:{conversation.id}:{bucket}"
        if not get_redis().set(key, "1", nx=True, ex=HANDOFF_WAIT_TTL_SECONDS):
            return
    except Exception:
        return
    text = (
        f"⏰ *{tenant.business_name}*: {_contact_label(conversation)} lleva {minutes} min esperando "
        "que le confirmes. La IA le dijo que por ese chat le confirmabas los detalles; "
        "si nadie le escribe, se enfría.\n\n"
        f"{_chat_link(conversation)}"
    )
    if not send_alerts(session, phones, text):
        log.warning("No se pudo recordar al dueño que confirme conv=%s", conversation.id)


def rescue_unanswered_handoff(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
) -> bool:
    """Pasaron unos minutos desde que la IA pasó el chat a una persona. Si nadie intervino
    desde la app y el cliente volvió a escribir, la IA retoma. Mensajes del celular no
    bloquean el rescate; solo cuenta si el panel dejó el chat en manual (ai_set_by_agent)."""
    since = _awaiting_human_since(conversation_id)
    if since is None:
        return True
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == tenant_id)
        .first()
    )
    if tenant is None or conversation is None:
        return True
    if conversation.ai_set_by_agent:
        clear_awaiting_human(conversation_id)
        return True
    if should_ai_respond(tenant, conversation):
        # La IA sigue atendiendo, pero le dijo al cliente que el negocio le confirma.
        _remind_owner_to_confirm(tenant, conversation, since=since)
        return True

    latest_in = (
        db.query(Message)
        .filter(Message.conversation_id == conversation_id, Message.direction == MessageDirection.IN.value)
        .order_by(Message.created_at.desc())
        .first()
    )
    pending = latest_in is not None and not (
        db.query(Message.id)
        .filter(
            Message.conversation_id == conversation_id,
            Message.direction == MessageDirection.OUT.value,
            Message.created_at > latest_in.created_at,
        )
        .first()
    )
    blocked_by_owner = (
        not tenant.is_active
        or not ai_allowed_in_chat(tenant, conversation)
        or not feature_allowed(tenant, "ai_replies")
        or conversation.status == ConversationStatus.EXCLUDED.value
    )
    if not pending or blocked_by_owner:
        _remind_owner_of_waiting_client(tenant, conversation, resumed=False)
        return True

    conversation.ai_active = True
    conversation.mode = ConversationMode.AUTO.value
    clear_awaiting_human(conversation_id)
    # Sin esto, el mensaje viejo del celular (recibo, «dame un momento») vuelve a apartar
    # la IA en el mismo process_ai_reply y el chat entra en un bucle rescue ↔ takeover.
    mark_ai_enabled_by_owner(conversation_id)
    db.commit()
    publish_conversation_updated(tenant.id, conversation)
    log.info("Nadie respondió al cliente: la IA retoma el chat conv=%s", conversation_id)
    record_incident(
        tenant.id,
        "system.ai_rescued_handoff",
        f"Nadie le respondió a {_contact_label(conversation)}: la IA retomó el chat",
        details={"conversation_id": str(conversation_id)},
        throttle_scope=str(conversation_id),
    )
    _remind_owner_of_waiting_client(tenant, conversation, resumed=True)
    return process_ai_reply(db, tenant_id=tenant_id, conversation_id=conversation_id, message_id=latest_in.id)


def _close_on_interest(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    session: WhatsAppSession,
    message: Message,
    category: str,
    send_farewell: bool = True,
) -> bool:
    """La primera vez que se detecta interés o desinterés la IA se apaga y el chat pasa a manual.
    Si el agente reactivó la IA después, solo se actualiza la etiqueta. True = no seguir respondiendo."""
    interest = _detect_interest(category, _turn_text(message))
    if interest is None:
        return False

    # Ya pagó: un mensaje de compra abre otro ciclo y la IA sigue atendiendo.
    if (
        conversation.interest_status == ConversationInterest.PAID.value
        and interest == ConversationInterest.INTERESTED.value
    ):
        conversation.interest_status = interest
        publish_conversation_updated(tenant.id, conversation)
        return False

    if _was_handed_off(conversation.id):
        conversation.interest_status = interest
        publish_conversation_updated(tenant.id, conversation)
        return False

    conversation.interest_status = interest
    conversation.ai_active = False
    conversation.mode = ConversationMode.MANUAL.value
    _mark_handed_off(conversation.id)
    if interest == ConversationInterest.INTERESTED.value:
        _await_human(tenant.id, conversation.id, message.id)
    publish_conversation_updated(tenant.id, conversation)

    if not send_farewell:
        return True
    text = (
        handoff_reply(tenant.business_name)
        if interest == ConversationInterest.INTERESTED.value
        else NO_INTEREST_REPLY
    )
    try:
        send_text_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            text=text,
            source=MessageSource.BOT.value,
        )
    except Exception:
        log.exception("Error enviando cierre %s conv=%s", interest, conversation.id)
    return True


def maybe_schedule_ai_for_conversation(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    allow_stale: bool = False,
) -> bool:
    """Encola IA si el último mensaje es entrante y aplica procesamiento."""
    from app.application.ai.ai_queue_service import enqueue_ai_reply_ids

    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == tenant_id)
        .first()
    )
    if not tenant or not conversation or not should_ai_respond(tenant, conversation):
        return False

    profile = get_or_create_tenant_profile(db, tenant_id)
    classify_mode = is_classify_only(profile)

    latest_in = _latest_meaningful_inbound(db, conversation_id)
    if latest_in is None:
        recent = _recent_inbound(db, conversation_id)
        if classify_mode or not recent or not _is_textless_opening(db, conversation_id, recent[0]):
            return False
        latest_in = recent[0]
    elif not is_respondable_text(text_for_ai(latest_in)) and not can_transcribe(latest_in):
        return False

    if not classify_mode and _already_answered(
        db,
        conversation_id,
        latest_in,
        ignore_message_id=_holding_message_id(latest_in.id),
    ):
        return False

    # El panel abierto refresca cada pocos segundos: sin esto, un envío que falla siempre
    # (contacto inalcanzable) gasta una respuesta de la IA en cada refresco.
    if not allow_stale and _send_failed_recently(latest_in.id):
        return False

    return enqueue_ai_reply_ids(
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        message_id=latest_in.id,
        db=db,
        allow_stale=allow_stale,
    )


def register_opt_out(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    reason: str = "opt_out",
) -> None:
    phone = conversation.contact_phone
    if not phone or phone.startswith("lid:"):
        conversation.status = ConversationStatus.EXCLUDED.value
        conversation.interest_status = ConversationInterest.NOT_INTERESTED.value
        conversation.ai_active = False
        return

    existing = (
        db.query(Exclusion)
        .filter(Exclusion.tenant_id == tenant.id, Exclusion.phone_e164 == phone)
        .first()
    )
    if existing is None:
        db.add(
            Exclusion(
                tenant_id=tenant.id,
                phone_e164=phone,
                reason=reason[:255],
            )
        )

    mark_phone_excluded(tenant.id, phone)
    conversation.status = ConversationStatus.EXCLUDED.value
    conversation.interest_status = ConversationInterest.NOT_INTERESTED.value
    conversation.ai_active = False
    publish_conversation_updated(tenant.id, conversation)


def _is_ai_noise(message: Message) -> bool:
    """Reacciones, stickers y adjuntos sin texto: solos no piden respuesta, y no deben tapar la
    pregunta que el cliente mandó justo antes («hola» + sticker)."""
    if is_reaction_only(message.body):
        return True
    if is_voice_note(message) or is_image(message):
        # Se transcriben / describen; sin Gemini no hay forma de entenderlos.
        return message.transcript is None and not gemini_client.is_configured()
    return not is_respondable_text(text_for_ai(message))


def _recent_inbound(db: Session, conversation_id: uuid.UUID) -> list[Message]:
    return (
        db.query(Message)
        .filter(
            Message.conversation_id == conversation_id,
            Message.direction == MessageDirection.IN.value,
        )
        .order_by(Message.created_at.desc())
        .limit(20)
        .all()
    )


def _latest_meaningful_inbound(db: Session, conversation_id: uuid.UUID) -> Optional[Message]:
    """Último entrante con algo que responder (texto, audio o imagen)."""
    return next((m for m in _recent_inbound(db, conversation_id) if not _is_ai_noise(m)), None)


def _is_latest_inbound(db: Session, conversation_id: uuid.UUID, message_id: uuid.UUID) -> bool:
    latest = _latest_meaningful_inbound(db, conversation_id)
    return latest is not None and latest.id == message_id


def _is_textless_opening(db: Session, conversation_id: uuid.UUID, message: Message) -> bool:
    """El cliente abrió el chat solo con un sticker o un adjunto: una persona saludaría de vuelta."""
    if is_reaction_only(message.body) or not _is_ai_noise(message):
        return False
    if is_voice_note(message) or is_image(message):
        return False
    has_outbound = (
        db.query(Message.id)
        .filter(Message.conversation_id == conversation_id, Message.direction == MessageDirection.OUT.value)
        .first()
        is not None
    )
    if has_outbound:
        return False
    recent = _recent_inbound(db, conversation_id)
    return bool(recent) and recent[0].id == message.id and all(_is_ai_noise(m) for m in recent)


def _is_first_contact(db: Session, conversation_id: uuid.UUID) -> bool:
    """Aún nadie le ha escrito: es el primer contacto aunque el cliente haya mandado varios mensajes."""
    return (
        db.query(Message.id)
        .filter(Message.conversation_id == conversation_id, Message.direction == MessageDirection.OUT.value)
        .first()
        is None
    )


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _client_turn(db: Session, message: Message) -> list[Message]:
    """Lo que el cliente escribió desde la última respuesta (nuestra o del dueño) hasta `message`."""
    last_out = (
        db.query(func.max(Message.created_at))
        .filter(
            Message.conversation_id == message.conversation_id,
            Message.direction == MessageDirection.OUT.value,
            Message.created_at <= message.created_at,
        )
        .scalar()
    )
    query = db.query(Message).filter(
        Message.conversation_id == message.conversation_id,
        Message.direction == MessageDirection.IN.value,
        Message.created_at <= message.created_at,
    )
    if last_out is not None:
        query = query.filter(Message.created_at > last_out)
    rows = query.order_by(Message.created_at.desc()).limit(CLIENT_TURN_MAX_MESSAGES).all()
    rows.reverse()
    return rows or [message]


def _turn_text(message: Message) -> str:
    """El cliente suele partir su idea en varios mensajes: las señales (interés, cita, «no gracias»)
    se buscan en todo lo que dijo desde nuestra última respuesta, no solo en el último pedazo."""
    try:
        db = object_session(message)
    except Exception:
        db = None
    if db is None:
        return text_for_ai(message)
    parts = [text_for_ai(m).strip() for m in _client_turn(db, message) if not _is_ai_noise(m)]
    return "\n".join(p for p in parts if p) or text_for_ai(message)


def _quiet_seconds_after(text: str) -> float:
    """Una pregunta completa casi siempre cierra la idea; un «hola» o una frase cortada casi nunca."""
    base = settings.ai_burst_quiet_seconds
    clean = (text or "").strip()
    if clean.endswith("?") or len(clean) >= 120:
        return base * 0.6
    if len(clean) <= 20 or clean.endswith((",", ":", "...", "…")):
        return base * 1.5
    return base


def _burst_started_at(turn: list[Message]) -> datetime:
    """Inicio de la ráfaga actual: mensajes seguidos sin una pausa larga entre ellos."""
    gap = timedelta(seconds=settings.ai_burst_quiet_seconds * 1.5)
    start = _as_utc(turn[-1].created_at)
    for row in reversed(turn[:-1]):
        at = _as_utc(row.created_at)
        if start - at > gap:
            break
        start = at
    return start


def _seconds_until_client_pauses(db: Session, message: Message) -> float:
    """Cuánto falta para dar por terminado lo que el cliente está escribiendo (0 = responder ya)."""
    quiet = _quiet_seconds_after(text_for_ai(message))
    if quiet <= 0 or message.created_at is None:
        return 0.0
    sent_at = _as_utc(message.created_at)
    deadline = min(
        sent_at + timedelta(seconds=quiet),
        _burst_started_at(_client_turn(db, message)) + timedelta(seconds=settings.ai_burst_max_wait_seconds),
    )
    wait = (deadline - datetime.now(timezone.utc)).total_seconds()
    return wait if wait >= 1 else 0.0


def _client_kept_writing(db: Session, conversation_id: uuid.UUID, message: Message) -> bool:
    """Llegó otro mensaje mientras se generaba la respuesta: esa respuesta ya quedó corta;
    el job del mensaje nuevo contesta todo junto."""
    latest = _latest_meaningful_inbound(db, conversation_id)
    return latest is not None and latest.id != message.id and latest.created_at > message.created_at


def _already_answered(
    db: Session,
    conversation_id: uuid.UUID,
    message: Message,
    *,
    ignore_message_id: Optional[str] = None,
) -> bool:
    """Le contestó la IA o el dueño. `ignore_message_id`: el «dame un momentico» no cuenta."""
    if db.query(
        owner_messages(db, conversation_id).filter(Message.created_at >= message.created_at).exists()
    ).scalar():
        return True
    query = db.query(Message.id).filter(
        Message.conversation_id == conversation_id,
        Message.direction == MessageDirection.OUT.value,
        Message.source == MessageSource.BOT.value,
        Message.created_at >= message.created_at,
    )
    if ignore_message_id:
        try:
            query = query.filter(Message.id != uuid.UUID(ignore_message_id))
        except ValueError:
            pass
    return query.first() is not None


def _redis_text(value) -> Optional[str]:
    if value is None:
        return None
    return value.decode() if isinstance(value, bytes) else str(value)


def _outage_key(message_id: uuid.UUID) -> str:
    return f"ai:outage:{message_id}"


def _holding_key(message_id: uuid.UUID) -> str:
    return f"ai:holding:{message_id}"


def _holding_message_id(message_id: uuid.UUID) -> Optional[str]:
    try:
        return _redis_text(get_redis().get(_holding_key(message_id)))
    except Exception:
        return None


def _bump_counter(key: str) -> Optional[int]:
    try:
        client = get_redis()
        count = int(client.incr(key))
        client.expire(key, OUTAGE_STATE_TTL_SECONDS)
        return count
    except Exception:
        return None


def _send_failed_recently(message_id: uuid.UUID) -> bool:
    try:
        return bool(get_redis().exists(f"ai:sendfail:{message_id}"))
    except Exception:
        return False


def _clear_outage_state(message_id: uuid.UUID) -> None:
    try:
        get_redis().delete(_outage_key(message_id), f"ai:sendfail:{message_id}")
    except Exception:
        pass


def _send_holding_reply(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    session: WhatsAppSession,
    is_first_contact: bool,
) -> None:
    try:
        if not get_redis().set(
            f"ai:holding_conv:{conversation.id}", "1", nx=True, ex=HOLDING_REPLY_COOLDOWN_SECONDS
        ):
            return
    except Exception:
        return
    text = random.choice(HOLDING_REPLIES_FIRST_CONTACT if is_first_contact else HOLDING_REPLIES)
    try:
        sent = send_text_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            text=text,
            source=MessageSource.BOT.value,
        )
        get_redis().set(_holding_key(message.id), str(sent.id), ex=OUTAGE_STATE_TTL_SECONDS)
    except Exception:
        log.exception("No se pudo enviar mensaje de espera conv=%s", conversation.id)


def _notify_owner_of_handoff(tenant: Tenant, conversation: Conversation) -> None:
    from app.application.conversations.interest_alert_service import alert_phones, send_alerts
    from app.shared.core.phone import resolve_display_name

    phones = alert_phones(tenant.profile)
    session = tenant.whatsapp_session
    if not phones or session is None:
        return
    try:
        if not get_redis().set(
            f"ai:handoff_owner_alert:{tenant.id}", "1", nx=True, ex=OWNER_HANDOFF_ALERT_COOLDOWN_SECONDS
        ):
            return
    except Exception:
        return
    name = resolve_display_name(
        conversation.contact_name, conversation.contact_phone, contact_jid=conversation.contact_jid or ""
    )
    text = (
        f"🔔 *{tenant.business_name}*: {name} está esperando respuesta. "
        "Te pasamos el chat para que le respondas tú.\n\n"
        f"{_notes_line(conversation)}{_chat_link(conversation)}"
    )
    if not send_alerts(session, phones, text):
        log.warning("No se pudo avisar al dueño del traspaso tenant=%s", tenant.id)


def _hand_off_after_outage(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    session: WhatsAppSession,
) -> None:
    from app.application.monitoring.dev_alerts import alert_dev

    conversation.mode = ConversationMode.MANUAL.value
    _await_human(tenant.id, conversation.id, message.id)
    publish_conversation_updated(tenant.id, conversation)
    try:
        send_text_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            text=OUTAGE_HANDOFF_REPLY,
            source=MessageSource.BOT.value,
        )
    except Exception:
        log.exception("No se pudo enviar traspaso a humano conv=%s", conversation.id)
    publish_panel_event(
        tenant.id,
        {
            "type": "ai.handoff",
            "conversation_id": str(conversation.id),
            "message": "Este cliente está esperando respuesta: el chat pasó a ti para que le respondas.",
        },
    )
    _notify_owner_of_handoff(tenant, conversation)
    record_incident(
        tenant.id,
        "system.ai_outage_handoff",
        f"La IA no respondió y el chat de {_contact_label(conversation)} pasó al dueño",
        details={"conversation_id": str(conversation.id)},
        throttle_scope=str(conversation.id),
    )
    alert_dev(
        f"ai:handoff:{tenant.id}",
        "Chats pasados al dueño porque la IA no respondió",
        f"Negocio: {tenant.business_name} ({tenant.id})\nConversación: {conversation.id}",
        severity="critical",
        throttle_seconds=1800,
    )


def _handle_ai_unavailable(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    session: WhatsAppSession,
    is_first_contact: bool,
) -> bool:
    from app.application.ai.ai_queue_service import schedule_ai_retry

    attempt = _bump_counter(_outage_key(message.id))
    if attempt is not None and attempt <= len(OUTAGE_RETRY_DELAYS_SECONDS):
        if attempt >= 2:
            _send_holding_reply(
                db,
                tenant=tenant,
                conversation=conversation,
                message=message,
                session=session,
                is_first_contact=is_first_contact,
            )
        try:
            schedule_ai_retry(
                tenant.id,
                conversation.id,
                message.id,
                delay_seconds=OUTAGE_RETRY_DELAYS_SECONDS[attempt - 1],
            )
            return True
        except Exception:
            log.exception("No se pudo programar reintento IA conv=%s", conversation.id)

    _hand_off_after_outage(db, tenant=tenant, conversation=conversation, message=message, session=session)
    return True


def _handle_unreadable_media(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    session: WhatsAppSession,
) -> bool:
    """Audio o imagen sin texto que no logramos entender: nunca dejar al cliente en visto."""
    if message.transcript is None:
        # No se pudo descargar o Gemini falló: se reintenta igual que una caída de la IA.
        return _handle_ai_unavailable(
            db,
            tenant=tenant,
            conversation=conversation,
            message=message,
            session=session,
            is_first_contact=_is_first_contact(db, conversation.id),
        )
    # Se procesó pero no hay nada entendible (audio sin voz, archivo enorme): pedirlo como lo haría una persona.
    text = UNREADABLE_AUDIO_REPLY if is_voice_note(message) else UNREADABLE_IMAGE_REPLY
    try:
        send_text_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            text=text,
            source=MessageSource.BOT.value,
        )
    except Exception:
        log.exception("No se pudo pedir que reenvíen el adjunto conv=%s", conversation.id)
        return False
    return True


def _expected_ai_send_block(exc: BaseException) -> bool:
    """Fallos normales de WhatsApp: no merecen correo rojo al desarrollador."""
    from app.application.whatsapp.messaging_policy import MessagingPolicyError
    from app.application.whatsapp.whatsapp_gateway import WhatsAppGatewayError

    if isinstance(exc, MessagingPolicyError):
        return True
    if isinstance(exc, WhatsAppGatewayError):
        lower = str(exc).lower()
        return any(
            token in lower
            for token in (
                "conectando",
                "escanear el qr",
                "desconect",
                "no connected",
                "not connected",
                "instance does not exist",
            )
        )
    return False


def _send_generated_reply(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    session: WhatsAppSession,
    reply,
) -> bool:
    try:
        send_reply_with_shortcut(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            reply=reply,
            allow_resend=wants_photos_again(
                _turn_text(message),
                reply,
                conversation_id=conversation.id,
                asked_at=message.created_at.timestamp() if message.created_at else 0.0,
            ),
        )
    except Exception as exc:
        if _expected_ai_send_block(exc):
            # Ventana de 24h cerrada o WA sin QR: esperado; no satura el correo de errores.
            log.warning(
                "IA no envió conv=%s: %s",
                conversation.id,
                str(exc)[:200],
            )
            lower = str(exc).lower()
            if any(token in lower for token in ("conectando", "desconect", "not connected", "no connected")):
                attempt = _bump_counter(f"ai:connretry:{message.id}")
                if attempt is not None and attempt <= len(CONNECTING_RETRY_DELAYS_SECONDS):
                    from app.application.ai.ai_queue_service import schedule_ai_retry

                    try:
                        schedule_ai_retry(
                            tenant.id,
                            conversation.id,
                            message.id,
                            delay_seconds=CONNECTING_RETRY_DELAYS_SECONDS[attempt - 1],
                        )
                    except Exception:
                        log.exception("No se pudo reintentar el envío mientras WhatsApp conecta conv=%s", conversation.id)
            return False
        log.exception("Error enviando respuesta IA conv=%s", conversation.id)
        # Instancia borrada o sin permiso: reintentar solo gastaría otra respuesta de la IA.
        permanent = getattr(exc, "status_code", None) in (401, 403, 404)
        if not permanent and _bump_counter(f"ai:sendfail:{message.id}") == 1:
            # Un tropiezo de Evolution suele pasar solo: reintentar antes de molestar al dueño.
            from app.application.ai.ai_queue_service import schedule_ai_retry

            try:
                schedule_ai_retry(
                    tenant.id, conversation.id, message.id, delay_seconds=SEND_RETRY_DELAY_SECONDS
                )
                return False
            except Exception:
                pass
        reason = str(exc).strip()[:220] or "WhatsApp rechazó el envío"
        record_incident(
            tenant.id,
            "system.ai_send_failed",
            f"No se pudo enviar la respuesta de la IA a {_contact_label(conversation)}: {reason}",
            details={
                "conversation_id": str(conversation.id),
                "error": reason,
                "status_code": getattr(exc, "status_code", None),
            },
        )
        _publish_ai_send_error(tenant, conversation.id, reason)
        _email_owner_send_failure(db, tenant, conversation, reason)
        return False
    _clear_outage_state(message.id)
    return True


def _booking_context(
    db: Session,
    *,
    tenant: Tenant,
    profile: Optional[TenantProfile],
    conversation: Conversation,
    history: list[Message],
) -> Optional[BookingContext]:
    if profile is None or not profile.ai_booking_enabled or not feature_allowed(tenant, "ai_booking"):
        return None
    today = datetime.now(BOGOTA).date()
    covered_until = today + timedelta(days=BOOKING_DAYS_AHEAD - 1)
    relink_orphan_appointments(db, conversation=conversation)
    upcoming = upcoming_appointments_for_conversation(
        db, tenant_id=tenant.id, conversation_id=conversation.id
    )
    # La fecha puede haberla dicho el cliente o la IA hace varios mensajes («el 21 con Juan»).
    talked = {d for m in history[-BOOKING_DATE_LOOKBACK:] for d in requested_dates(text_for_ai(m), today)}
    talked |= {row.starts_at.astimezone(BOGOTA).date() for row in upcoming}
    asked = {d for d in talked if d > covered_until}
    free_slots = collect_upcoming_free_slots(
        db, tenant_id=tenant.id, days=BOOKING_DAYS_AHEAD, limit=None, extra_days=asked
    )
    return BookingContext(
        free_slots=free_slots,
        existing_appointment="; ".join(
            describe_appointment(row) + (f" ({row.notes})" if row.notes else "") for row in upcoming
        ),
        staff_label=staff_label(profile),
        covered_until=covered_until.isoformat(),
        extra_days=tuple(d.isoformat() for d in sorted(asked)),
        booked=tuple(
            (
                row.starts_at.astimezone(BOGOTA).date().isoformat(),
                row.starts_at.astimezone(BOGOTA).strftime("%H:%M"),
                row.staff.name if row.staff is not None else "",
            )
            for row in upcoming
        ),
    )


def _day_in_talk(history: list[Message]) -> Optional[str]:
    """El último día concreto del que se habló, para ofrecer horas de ese día."""
    today = datetime.now(BOGOTA).date()
    for m in reversed(history[-BOOKING_DATE_LOOKBACK:]):
        days = requested_dates(text_for_ai(m), today)
        if days:
            return max(days).isoformat()
    return None


def _greeting_only(flows: FlowPlan) -> Optional[AiGeneratedReply]:
    """Sin IA, el saludo del negocio igual sale: es texto fijo del dueño."""
    return AiGeneratedReply(message="", flow_id=flows.auto_id) if flows.auto_id else None


# WhatsApp Business ya mandó «¡Hola! Bienvenido…»; si la IA lo repite el cliente ve dos saludos.
_WA_GREETING_ALREADY_BLOCK = (
    "\n\nEn este chat YA salió el saludo automático de WhatsApp Business "
    "(Bienvenido / «con gusto te ayudamos» / pedir fechas). "
    "PROHIBIDO volver a saludar con «¡Hola!», «Bienvenido» o copiar ese texto. "
    "Responde de una a lo que pide el cliente (fechas, precio, habitación, dirección, etc.)."
)


def _whatsapp_business_already_greeted(history: list[Message]) -> bool:
    return any(
        m.direction == MessageDirection.OUT.value
        and m.source == MessageSource.AGENT.value
        and is_whatsapp_business_greeting(m.body or "")
        for m in history
    )


def _strip_duplicate_welcome(text: str) -> str:
    """Quita el párrafo inicial de Bienvenido si WhatsApp Business ya saludó."""
    raw = (text or "").strip()
    if not raw:
        return raw
    parts = [p.strip() for p in raw.split("\n\n") if p.strip()]
    if not parts:
        return raw
    first = parts[0].lower()
    if "bienvenido" in first or (
        first.startswith("¡hola") and "hotel" in first and "cannes" in first
    ):
        parts = parts[1:]
        if parts and "con gusto te ayudamos" in parts[0].lower() and "?" not in parts[0]:
            parts = parts[1:]
    return "\n\n".join(parts).strip() or raw


def _generate_without_stalling(generate, *, booking: Optional[BookingContext], history: list[Message], **kwargs):
    """Con la agenda delante, «déjame revisar y te confirmo» deja al cliente esperando a nadie."""
    if booking is None:
        return generate(history=history, booking=booking, **kwargs)
    inbound = [text_for_ai(m) for m in reversed(history) if m.direction == MessageDirection.IN.value][:3]
    previous_bot = next(
        (m.body or "" for m in reversed(history) if m.source == MessageSource.BOT.value), ""
    )
    day = _day_in_talk(history)
    # Tras un «ok», la hora que pidió está unos mensajes atrás.
    slot_note = next(
        (n for n in (requested_slot_note(t, booking.free_slots, day, booking.booked) for t in inbound) if n), ""
    )
    note = "\n".join(p for p in (slot_note, pending_promise_note(previous_bot)) if p)
    # «Te escribo apenas tenga la confirmación» no nombra la agenda; el mensaje anterior sí.
    context = " ".join([*(inbound[:1]), previous_bot])
    reply = generate(history=history, booking=booking, correction=note, **kwargs)
    if reply is None or not reply.message.strip():
        return reply
    if not stalls_on_agenda(reply.message, context, booking.free_slots):
        return reply
    log.info("IA dijo «ya te confirmo» teniendo la agenda; se le pide otra vez")
    try:
        retry = generate(
            history=history,
            booking=booking,
            correction="\n".join(p for p in (note, stall_correction(reply.message)) if p),
            **kwargs,
        )
    except DeepSeekError:
        retry = None
    if retry is not None and retry.message.strip() and not stalls_on_agenda(
        retry.message, context, booking.free_slots
    ):
        return retry
    return replace(
        reply,
        message=available_options_message(booking.free_slots, day=_day_in_talk(history)),
        book_slot=None,
        shortcut_id=None,
        stage=STAGE_INTERESTED,
    )


def _contact_label(conversation: Conversation) -> str:
    from app.shared.core.phone import resolve_display_name

    return resolve_display_name(
        conversation.contact_name, conversation.contact_phone, contact_jid=conversation.contact_jid or ""
    )


def _notes_line(conversation: Conversation) -> str:
    notes = notes_of(conversation)
    return f"Lo que sabemos: {' · '.join(notes)}\n" if notes else ""


def _contact_line(conversation: Conversation) -> str:
    from app.shared.core.phone import format_display_phone, is_valid_whatsapp_phone

    label = _contact_label(conversation)
    phone = conversation.contact_phone or ""
    if is_valid_whatsapp_phone(phone) and label != format_display_phone(phone):
        return f"Cliente: {label} · {format_display_phone(phone)}"
    return f"Cliente: {label}"


def _send_sales_alert(
    tenant: Tenant,
    *,
    key: str,
    ttl_seconds: int,
    text: str,
    skip_phone: Optional[str] = None,
    sales: bool = True,
) -> None:
    """Ventas listas y citas: al dueño y a quienes despachan. sales=False: solo a quienes reciben todo."""
    from app.application.conversations.interest_alert_service import alert_phones, send_alerts
    from app.shared.core.phone import phone_match_tail

    phones = [
        p for p in alert_phones(tenant.profile, sales=sales) if not (skip_phone and phone_match_tail(p, skip_phone))
    ]
    session = tenant.whatsapp_session
    if not phones or session is None:
        return
    try:
        if not get_redis().set(key, "1", nx=True, ex=ttl_seconds):
            return
    except Exception:
        return
    if not send_alerts(session, phones, text):
        log.warning("No se pudo enviar aviso al equipo tenant=%s key=%s", tenant.id, key)


def _notify_assigned_staff(tenant: Tenant, appointment) -> Optional[str]:
    """Avisa a quien atiende la cita. Devuelve su número si se le avisó."""
    from app.application.appointments.staff_notify import build_staff_notice, send_staff_notice

    notice = build_staff_notice(tenant, appointment)
    if notice is None:
        return None
    try:
        if not get_redis().set(f"ai:staff_notice:{appointment.id}", "1", nx=True, ex=24 * 3600):
            return notice.phone
    except Exception:
        return None
    return notice.phone if send_staff_notice(notice) else None


def _chat_link(conversation: Conversation) -> str:
    from app.application.conversations.interest_alert_service import panel_chat_link

    return f"👉 Abrir el chat: {panel_chat_link(conversation.id)}"


def _resolve_stage(
    reply: AiGeneratedReply,
    *,
    message: Message,
    shortcuts: list[dict],
    booking: Optional[BookingContext],
    selling: bool = False,
) -> str:
    """La IA lee toda la conversación; las palabras clave solo suben la etapa, nunca la bajan."""
    text = _turn_text(message)
    stage = reply.stage
    # «Sí, confirmo» justo después de que la IA agendó es sobre esa cita, no una venta por cerrar.
    scheduling = booking is not None and (
        reply.book_slot is not None
        or detect_scheduling_interest(text)
        or (bool(booking.booked) and detect_slot_confirmation(text))
    )
    if detect_closing_intent(text) and not scheduling:
        stage = _max_stage(stage, STAGE_CLOSING)
    elif detect_interest_signal(text):
        stage = _max_stage(stage, STAGE_INTERESTED)
    if reply.photo_ref or (
        reply.shortcut_id
        and any(
            str(s.get("id")) == reply.shortcut_id and s.get("type") in ("image", "document") for s in shortcuts
        )
    ):
        stage = _max_stage(stage, STAGE_INTERESTED)
    if scheduling and stage == STAGE_CLOSING:
        # Con agenda activa, quien pide cita la agenda la IA: no hace falta pasar el chat.
        stage = STAGE_INTERESTED
    if (
        selling
        and stage == STAGE_CLOSING
        and reply.message != BOOKING_HANDOFF_MESSAGE
        and not (booking is None and detect_scheduling_interest(text))
    ):
        # Con medios de pago la IA cierra la venta sola: el chat pasa al dueño solo si ella lo necesita.
        stage = STAGE_INTERESTED
    if promises_follow_up(reply.message):
        # Prometió escribir después y la IA no escribe sola: alguien tiene que cumplirlo.
        stage = STAGE_CLOSING
    return stage


def _max_stage(a: str, b: str) -> str:
    return a if STAGE_RANK.get(a, 0) >= STAGE_RANK.get(b, 0) else b


def _substantive_inbound_count(db: Session, conversation_id: uuid.UUID) -> int:
    """Msgs del cliente con contenido real (no solo hola/ok/emoji): sirven para no marcar
    interesado en el primer «¿precio?»."""
    rows = (
        db.query(Message.body)
        .filter(
            Message.conversation_id == conversation_id,
            Message.direction == MessageDirection.IN.value,
        )
        .all()
    )
    greetings = {
        "hola",
        "buenas",
        "buen dia",
        "buen día",
        "buenos dias",
        "buenos días",
        "buenas tardes",
        "buenas noches",
        "ok",
        "k",
        "si",
        "sí",
        "ya",
        "gracias",
    }
    n = 0
    for (body,) in rows:
        raw = (body or "").strip()
        if not raw or is_reaction_only(raw):
            continue
        caption = media_caption(raw)
        if _detect_media_type_from_body(raw) and not caption:
            # foto/audio sin texto cuenta como una pregunta/dato del cliente
            n += 1
            continue
        lower = " ".join((caption or raw).lower().split())
        if lower in greetings or len(lower) <= 2:
            continue
        n += 1
    return n


def _interest_min_client_messages(tenant: Tenant) -> int:
    from app.application.platform.tenant_overrides import limit_override

    raw = limit_override(tenant, "interest_min_client_messages")
    return max(0, int(raw or 0))


def _apply_stage(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    stage: str,
    booking_tip: bool = False,
    chosen: str = "",
) -> None:
    from app.application.ai.ai_qualify_service import starts_new_sale

    was_paid = conversation.interest_status == ConversationInterest.PAID.value
    if stage == STAGE_CHATTING:
        # Pagó y solo sigue la charla: se queda en pagó. Si vuelve a cotizar, otro ciclo.
        if was_paid and starts_new_sale(_turn_text(message)):
            conversation.interest_status = ConversationInterest.INTERESTED.value
            publish_conversation_updated(tenant.id, conversation)
        return
    # Interesado prematuro: algunos negocios (ej. glamping) quieren 2–3 preguntas de producto
    # antes de etiquetar. El «cierre» (ya quiere reservar/pagar) sí marca de una.
    # Quien ya pagó y vuelve a preguntar no espera ese mínimo: es un ciclo nuevo.
    min_msgs = _interest_min_client_messages(tenant)
    if min_msgs > 0 and stage == STAGE_INTERESTED and not was_paid:
        engaged = _substantive_inbound_count(db, conversation.id)
        if engaged < min_msgs:
            log.info(
                "IA no marca interesado aún conv=%s: %s/%s msgs del cliente",
                conversation.id,
                engaged,
                min_msgs,
            )
            return
    changed = conversation.interest_status != ConversationInterest.INTERESTED.value
    conversation.interest_status = ConversationInterest.INTERESTED.value
    chosen_line = f"Eligió: *{chosen}*\n" if chosen else ""
    if chosen and stage != STAGE_CLOSING:
        _send_sales_alert(
            tenant,
            key=f"ai:chosen_alert:{conversation.id}:{hashlib.sha1(chosen.lower().encode()).hexdigest()[:10]}",
            ttl_seconds=CHOSEN_ALERT_COOLDOWN_SECONDS,
            text=(
                f"🎯 *{tenant.business_name}*: {_contact_label(conversation)} eligió *{chosen}*. "
                "La IA le está confirmando los detalles; si quieres cerrar tú, escríbele y ella se aparta.\n\n"
                f"{_contact_line(conversation)}\n{_notes_line(conversation)}{_chat_link(conversation)}"
            ),
        )
        log.info("Cliente eligió producto conv=%s", conversation.id)
    if stage == STAGE_CLOSING:
        # La IA no suelta el chat: un cliente listo para comprar no puede quedar hablándole al vacío
        # (a veces la última respuesta le acaba de hacer una pregunta). Se aparta cuando escriben
        # desde la app (panel); el celular ya no fuerza modo manual.
        _mark_handed_off(conversation.id)
        _mark_awaiting_owner(tenant.id, conversation.id, message.id)
        changed = True
        snippet = " ".join(_turn_text(message).split())[:200]
        _send_sales_alert(
            tenant,
            key=f"ai:closing_alert:{conversation.id}",
            ttl_seconds=CLOSING_ALERT_COOLDOWN_SECONDS,
            text=(
                f"🔥 *{tenant.business_name}*: {_contact_label(conversation)} ya quiere comprar. "
                "La IA lo sigue atendiendo; apenas le escribas, se aparta para que cierres tú la venta.\n\n"
                f"{_contact_line(conversation)}\n{chosen_line}{_notes_line(conversation)}"
                f"Último mensaje: «{snippet}»\n\n{_chat_link(conversation)}"
                + (BOOKING_TIP if booking_tip else "")
            ),
        )
        log.info("IA entrega chat listo para cerrar conv=%s", conversation.id)
        record_incident(
            tenant.id,
            "system.ai_handoff_closing",
            f"{_contact_label(conversation)} quiere comprar: se avisó al dueño para que cierre la venta",
            details={"conversation_id": str(conversation.id)},
            throttle_seconds=CLOSING_ALERT_COOLDOWN_SECONDS,
            throttle_scope=str(conversation.id),
        )
    if changed:
        publish_conversation_updated(tenant.id, conversation)


def _deliver_reply(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    session: WhatsAppSession,
    reply: AiGeneratedReply,
    shortcuts: list[dict],
    booking: Optional[BookingContext],
    products: Optional[list[Product]] = None,
) -> bool:
    if _client_kept_writing(db, conversation.id, message):
        log.info("IA no envía: el cliente siguió escribiendo conv=%s", conversation.id)
        return False
    # Redactar tarda segundos: el dueño pudo apagar la IA o escribir él mientras tanto.
    db.refresh(tenant)
    db.refresh(conversation)
    if not should_ai_respond(tenant, conversation):
        log.info("IA no envía: la apagaron mientras redactaba conv=%s", conversation.id)
        return False
    if _owner_took_over(db, tenant=tenant, conversation=conversation):
        log.info("IA no envía: el dueño respondió mientras redactaba conv=%s", conversation.id)
        return False
    # El celular ya no pasa el chat a manual, pero si el dueño ya contestó este mensaje
    # la IA no manda otra respuesta encima. El «dame un momentico» no cuenta como respuesta.
    if _already_answered(
        db,
        conversation.id,
        message,
        ignore_message_id=_holding_message_id(message.id),
    ):
        log.info("IA no envía: ya le contestaron mientras redactaba conv=%s", conversation.id)
        return False

    appointment = None
    repeated = None
    inferred = None
    changed_existing = False
    if booking is not None and reply.cancel_slot:
        cancelled = try_cancel_booking(db, tenant=tenant, conversation=conversation)
        if cancelled is None:
            reply = replace(
                reply,
                message="¿Cuál cita quieres cancelar? Dime el día y la hora.",
                cancel_slot=False,
                book_slot=None,
                move_slot=None,
            )
        else:
            reply = replace(reply, cancel_slot=False, book_slot=None, move_slot=None)
            changed_existing = True
            log.info("IA canceló cita conv=%s", conversation.id)
    elif booking is not None and reply.move_slot is not None:
        moved = try_move_booking(db, tenant=tenant, conversation=conversation, slot=reply.move_slot)
        if moved is None:
            slot = reply.move_slot
            fresh = collect_upcoming_free_slots(
                db,
                tenant_id=tenant.id,
                days=BOOKING_DAYS_AHEAD,
                limit=None,
                extra_days={date.fromisoformat(slot.date)},
            )
            options = nearest_slots(fresh, day=slot.date, start=slot.start)
            reply = replace(reply, message=slot_taken_message(options), shortcut_id=None, move_slot=None, book_slot=None)
        else:
            from app.application.appointments.google_calendar_service import sync_appointment_calendar

            sync_appointment_calendar(db, tenant, moved)
            reply = replace(reply, move_slot=None, book_slot=None)
            changed_existing = True
            log.info("IA movió cita conv=%s appointment=%s", conversation.id, moved.id)
    if (
        not changed_existing
        and booking is not None
        and reply.book_slot is None
        and not reply.cancel_slot
        and reply.move_slot is None
    ):
        inferred = infer_claimed_booking(
            reply.message, booking.free_slots, today=datetime.now(BOGOTA).date()
        )
        if inferred is not None:
            log.info("IA confirmó cita sin book_slot; se agenda lo que dijo conv=%s", conversation.id)
            reply = replace(reply, book_slot=inferred)
    if reply.book_slot is not None and booking is not None:
        repeated = already_booked(
            db,
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            slot=reply.book_slot,
            client_text=_turn_text(message),
            inferred=inferred is not None,
            reply_text=reply.message,
        )
    if repeated is not None:
        log.info("IA repitió una cita que ya existe; no se agenda otra conv=%s", conversation.id)
        reply = replace(reply, book_slot=None)
    elif reply.book_slot is not None and booking is not None:
        appointment = try_create_booking(
            db,
            tenant=tenant,
            conversation=conversation,
            slot=reply.book_slot,
            client_name=_contact_label(conversation),
        )
        if appointment is None:
            slot = reply.book_slot
            preferred = requested_staff(db, tenant.id, slot.staff)
            fresh = collect_upcoming_free_slots(
                db,
                tenant_id=tenant.id,
                days=BOOKING_DAYS_AHEAD,
                limit=None,
                staff_id=preferred.id if preferred else None,
                extra_days={date.fromisoformat(slot.date)},
            )
            options = nearest_slots(fresh, day=slot.date, start=slot.start)
            reply = replace(reply, message=slot_taken_message(options), shortcut_id=None, book_slot=None)
        else:
            from app.application.appointments.google_calendar_service import sync_appointment_calendar

            sync_appointment_calendar(db, tenant, appointment)
            reply = replace(reply, message=assigned_staff_note(reply.message, appointment))

    own = denies_own_booking(reply.message, booking.booked) if booking is not None and appointment is None else None
    if own is not None:
        log.warning("IA dijo que no había cupo en la hora de la cita del propio cliente conv=%s", conversation.id)
        reply = replace(reply, message=own_booking_message(own), book_slot=None, shortcut_id=None)

    if (
        appointment is None
        and repeated is None
        and claims_booking(reply.message)
        and not (booking is not None and booking.existing_appointment)
    ):
        # Nunca dejar al cliente creyendo que tiene cita si no quedó en la agenda.
        if booking is not None:
            log.warning("IA dijo que agendó sin horario válido; se pide el horario conv=%s", conversation.id)
            reply = replace(
                reply, message=confirm_slot_message(booking.free_slots), book_slot=None, shortcut_id=None
            )
        else:
            log.warning("IA dijo que agendó con la agenda apagada; se pasa al equipo conv=%s", conversation.id)
            reply = replace(reply, message=BOOKING_HANDOFF_MESSAGE, book_slot=None, stage=STAGE_CLOSING)

    client_turn = _turn_text(message)
    sendable_files = shortcuts + flow_document_shortcuts(db, tenant.id)
    reply = attach_promised_media(
        reply,
        client_text=client_turn,
        products=products or [],
        shortcuts=sendable_files,
        recent=_recent_texts(db, conversation.id),
    )
    if asks_to_resend(client_turn) and not reply.shortcut_id and not reply.photo_ref:
        resent = resolve_document_resend(
            db,
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            client_text=client_turn,
            shortcuts=shortcuts,
        )
        if resent:
            log.info("Cliente pidió reenviar el PDF; se adjunta conv=%s", conversation.id)
            reply = replace(reply, shortcut_id=resent)

    # Solo cambia lo que lee el cliente: la etapa se decide con la promesa original (avisa al dueño).
    promised = without_wait_promise(reply.message)
    if promised != reply.message:
        log.info("IA prometió responder en minutos; se quita la promesa conv=%s", conversation.id)
    cleaned = without_copied_file_marker(without_internal_refs(promised, products or []))
    if not cleaned and reply.shortcut_id:
        cleaned = "Aquí te lo comparto."
    outgoing = replace(reply, message=cleaned)

    if not _send_generated_reply(
        db, tenant=tenant, conversation=conversation, message=message, session=session, reply=outgoing
    ):
        return False
    if reply.missing:
        _record_missing_info(db, tenant=tenant, conversation=conversation, message=message, topic=reply.missing)

    if appointment is not None:
        log.info("IA agendó cita conv=%s appointment=%s", conversation.id, appointment.id)
        record_incident(
            tenant.id,
            "system.ai_booked_appointment",
            f"La IA agendó una cita para {_contact_label(conversation)} — {describe_appointment(appointment)}",
            details={"conversation_id": str(conversation.id), "appointment_id": str(appointment.id)},
            throttle_scope=str(appointment.id),
        )
        staff_phone = _notify_assigned_staff(tenant, appointment)
        _send_sales_alert(
            tenant,
            key=f"ai:booking_alert:{appointment.id}",
            ttl_seconds=24 * 3600,
            text=(
                f"📅 *{tenant.business_name}*: la IA agendó una cita para "
                f"{_contact_label(conversation)} — {describe_appointment(appointment)}.\n\n"
                f"{_contact_line(conversation)}\n"
                f"{_chat_link(conversation)}"
            ),
            skip_phone=staff_phone,
        )
    selling = bool(payment_methods_of(tenant.profile))
    stage = _resolve_stage(reply, message=message, shortcuts=shortcuts, booking=booking, selling=selling)
    if selling and reply.order is not None:
        _save_order(db, tenant, conversation, reply.order)
        _alert_order(tenant, conversation, reply.order, _reserve_stock_once(db, tenant, conversation, reply.order))
        stage = _max_stage(stage, STAGE_INTERESTED)
    if reply.chosen:
        stage = _max_stage(stage, STAGE_INTERESTED)
    _apply_stage(
        db,
        tenant=tenant,
        conversation=conversation,
        message=message,
        stage=stage,
        booking_tip=_could_have_booked(db, tenant, message),
        chosen=reply.chosen,
    )
    from app.application.conversations.client_stage import settle_from_orders

    if settle_from_orders(db, conversation, _turn_text(message)):
        db.commit()
        publish_conversation_updated(tenant.id, conversation)
    return True


def _record_missing_info(
    db: Session, *, tenant: Tenant, conversation: Conversation, message: Message, topic: str
) -> None:
    """La IA no tenía el dato: se anota para que el dueño lo responda una vez y no se repita."""
    question = _turn_text(message)
    try:
        recorded = record_missing_info(
            db, tenant_id=tenant.id, conversation_id=conversation.id, topic=topic, question=question
        )
        db.commit()
    except Exception:
        db.rollback()
        log.exception("No se pudo anotar la pregunta sin respuesta conv=%s", conversation.id)
        return
    if recorded is None:
        return
    row, is_new = recorded
    log.info("IA no sabía «%s» conv=%s nueva=%s", row.topic, conversation.id, is_new)
    publish_panel_event(tenant.id, {"type": "ai_questions.updated"})
    if not is_new:
        return
    snippet = " ".join(question.split())[:160]
    _send_sales_alert(
        tenant,
        key=f"ai:question_alert:{row.id}",
        ttl_seconds=24 * 3600,
        sales=False,
        text=(
            f"❓ *{tenant.business_name}*: {_contact_label(conversation)} preguntó «{snippet}» "
            f"y la IA no tenía este dato: *{row.topic}*.\n\n"
            "Respóndelo en Personalizar IA → Preguntas pendientes: la IA se lo confirma al cliente "
            "y lo aprende para la próxima vez (o respóndele tú en el chat). Si es un producto, agrégalo en "
            "Inventario (puedes subir tu Excel, Word o PDF con todos de una vez).\n\n"
            f"{_contact_line(conversation)}\n"
            f"{_chat_link(conversation)}"
        ),
    )


def _save_order(db: Session, tenant: Tenant, conversation: Conversation, order: OrderSummary) -> None:
    try:
        saved = record_ai_order(db, tenant, conversation, order)
        db.commit()
    except Exception:
        db.rollback()
        log.exception("No se pudo guardar el pedido conv=%s", conversation.id)
        return
    if saved is not None:
        try:
            from app.application.integrations.company_mail_service import try_ai_notice

            try_ai_notice(db, tenant, saved)
            db.commit()
        except Exception:
            db.rollback()
            log.exception("No se pudo avisar la venta por correo conv=%s", conversation.id)
        try:
            from app.application.integrations.google_sheets_service import sync_order_sheet

            sync_order_sheet(db, tenant, saved)
            db.commit()
        except Exception:
            db.rollback()
            log.exception("No se pudo dejar el pedido en Google Sheets conv=%s", conversation.id)
        publish_panel_event(tenant.id, {"type": "orders.updated"})


def _reserve_stock_once(
    db: Session, tenant: Tenant, conversation: Conversation, order: OrderSummary
) -> list[StockChange]:
    """La IA repite el pedido en cada respuesta: las unidades se descuentan una sola vez."""
    if not order.lines:
        return []
    try:
        if not get_redis().set(f"ai:order_stock:{conversation.id}", "1", nx=True, ex=ORDER_ALERT_TTL_SECONDS):
            return []
    except Exception:
        return []
    try:
        changes = reserve_order_stock(db, tenant.id, order.lines)
        db.commit()
    except Exception:
        db.rollback()
        log.exception("No se pudo descontar el pedido conv=%s", conversation.id)
        return []
    if changes:
        publish_panel_event(tenant.id, {"type": "products.updated"})
    return changes


def _stock_lines(changes: list[StockChange]) -> list[str]:
    lines = []
    for change in changes:
        if change.left == 0:
            lines.append(f"• ⚠️ Se agotó {change.name}: la IA ya no lo ofrece. Si te llega más, súmalo en el panel.")
        else:
            lines.append(f"• Quedan {change.left} de {change.name}")
    return lines


def _alert_order(
    tenant: Tenant, conversation: Conversation, order: OrderSummary, stock: list[StockChange] = ()
) -> None:
    """Un aviso cuando el pedido queda listo y otro cuando el cliente manda el comprobante."""
    kind = "paid" if order.paid else "new"
    if order.paid:
        headline = f"🧾 *{tenant.business_name}*: {_contact_label(conversation)} mandó un comprobante de pago."
    else:
        headline = f"🛍️ *{tenant.business_name}*: la IA cerró un pedido de {_contact_label(conversation)}."
    lines = [headline, "", f"• Pedido: {order.items}"]
    if order.total:
        lines.append(f"• Total: {order.total}")
    if order.customer:
        lines.append(f"• A nombre de: {order.customer}")
    if order.delivery:
        lines.append(f"• Entrega: {order.delivery}")
    if order.paid:
        via = f" por {order.payment}" if order.payment else ""
        lines.append(f"• Pago{via}: SIN CONFIRMAR. Un comprobante puede ser falso; revisa en tu banco o Nequi que la plata llegó antes de despachar.")
    else:
        lines.append(f"• Pago: {order.payment or 'aún no'} (pendiente del comprobante)")
    lines += _stock_lines(list(stock))
    lines += ["", _contact_line(conversation), _chat_link(conversation)]
    _send_sales_alert(
        tenant,
        key=f"ai:order_alert:{conversation.id}:{kind}",
        ttl_seconds=ORDER_ALERT_TTL_SECONDS,
        text="\n".join(lines),
    )
    if order.paid:
        try:
            # Si el pedido y el pago llegan en la misma respuesta, sobra el aviso de «pedido nuevo».
            get_redis().set(f"ai:order_alert:{conversation.id}:new", "1", nx=True, ex=ORDER_ALERT_TTL_SECONDS)
        except Exception:
            pass
    log.info("IA cerró pedido conv=%s pagado=%s", conversation.id, order.paid)
    record_incident(
        tenant.id,
        "system.ai_order_paid" if order.paid else "system.ai_order_new",
        f"{_contact_label(conversation)}: {'mandó comprobante de' if order.paid else 'pidió'} {order.items}"
        + (f" — {order.total}" if order.total else ""),
        details={"conversation_id": str(conversation.id)},
        throttle_seconds=ORDER_ALERT_TTL_SECONDS,
        throttle_scope=f"{conversation.id}:{kind}",
    )


def _could_have_booked(db: Session, tenant: Tenant, message: Message) -> bool:
    """El cliente pidió cita y la agenda de la IA está apagada: el dueño debe saber que puede encenderla."""
    profile = tenant.profile
    return (
        profile is not None
        and not profile.ai_booking_enabled
        and feature_allowed(tenant, "ai_booking")
        and detect_scheduling_interest(_turn_text(message))
    )


def _client_is_waiting_on_us(db: Session, conversation_id: uuid.UUID, message: Message) -> bool:
    """Un «ok» suelto no pide respuesta, salvo que conteste a una pregunta nuestra o a un
    «ya te confirmo»: ahí el cliente se queda esperando."""
    last_bot = (
        db.query(Message.body)
        .filter(
            Message.conversation_id == conversation_id,
            Message.direction == MessageDirection.OUT.value,
            Message.source == MessageSource.BOT.value,
            Message.created_at <= message.created_at,
            Message.id != message.id,
        )
        .order_by(Message.created_at.desc())
        .first()
    )
    if last_bot is None:
        return False
    body = last_bot[0] or ""
    return "?" in body or promises_follow_up(body)


def _recent_texts(db: Session, conversation_id: uuid.UUID, limit: int = 8) -> tuple[str, ...]:
    query = db.query(Message).filter(Message.conversation_id == conversation_id)
    since = _memory_from(conversation_id)
    if since is not None:
        query = query.filter(Message.created_at > since)
    rows = query.order_by(Message.created_at.desc()).limit(limit).all()
    return tuple(t for t in (text_for_ai(m).strip() for m in rows) if t)


_TEAM_STYLE_DAYS = 30
_TEAM_STYLE_MIN_CHARS = 60


def _team_style(db: Session, tenant_id: uuid.UUID) -> str:
    from app.application.ai.ai_human_service import team_style_block

    since = datetime.now(timezone.utc) - timedelta(days=_TEAM_STYLE_DAYS)
    rows = (
        db.query(Message.body)
        .filter(
            Message.tenant_id == tenant_id,
            Message.created_at >= since,
            Message.direction == MessageDirection.OUT.value,
            Message.source == MessageSource.AGENT.value,
            func.length(Message.body) >= _TEAM_STYLE_MIN_CHARS,
        )
        .order_by(Message.created_at.desc())
        .limit(40)
        .all()
    )
    return team_style_block([body for (body,) in rows if body and not body.startswith("[")])


def _memory_key(conversation_id: uuid.UUID) -> str:
    return f"ai:memory_from:{conversation_id}"


def reset_ai_memory(conversation_id: uuid.UUID, at: Optional[datetime] = None) -> datetime:
    """La IA arranca de cero en este chat: lo anterior sigue guardado, pero ya no lo lee.
    Borrar mensajes no sirve: la sincronización con WhatsApp los vuelve a traer."""
    at = at or datetime.now(timezone.utc)
    get_redis().set(_memory_key(conversation_id), at.isoformat())
    return at


def _memory_from(conversation_id: uuid.UUID) -> Optional[datetime]:
    try:
        raw = get_redis().get(_memory_key(conversation_id))
    except Exception:
        return None
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.decode() if isinstance(raw, bytes) else raw)
    except ValueError:
        return None


def _load_history(db: Session, conversation_id: uuid.UUID) -> list[Message]:
    query = db.query(Message).filter(Message.conversation_id == conversation_id)
    since = _memory_from(conversation_id)
    if since is not None:
        query = query.filter(Message.created_at > since)
    return query.order_by(Message.created_at.asc()).all()


def _publish_quota_error(tenant: Tenant, conversation_id: uuid.UUID, err: str) -> None:
    record_incident(
        tenant.id,
        "system.ai_quota_reached",
        err,
        throttle_seconds=6 * 3600,
    )
    publish_panel_event(
        tenant.id,
        {
            "type": "ai.error",
            "conversation_id": str(conversation_id),
            "error": err,
        },
    )


def _publish_ai_send_error(tenant: Tenant, conversation_id: uuid.UUID, reason: str) -> None:
    publish_panel_event(
        tenant.id,
        {
            "type": "ai.error",
            "conversation_id": str(conversation_id),
            "error": f"No se pudo enviar la respuesta automática: {reason}"[:300],
        },
    )


def _email_owner_send_failure(db: Session, tenant: Tenant, conversation: Conversation, reason: str) -> None:
    """El dueño puede no tener el panel abierto: el motivo real también sale por correo."""
    from app.application.billing.credit_service import _tenant_owner
    from app.infrastructure.cache.redis_client import get_redis
    from app.infrastructure.email.email_service import send_billing_email

    try:
        if not get_redis().set(f"ai:sendfail-mail:{tenant.id}:{conversation.id}", "1", nx=True, ex=3600):
            return
    except Exception:
        log.debug("No se pudo limitar el correo de fallo de envío", exc_info=True)
    owner = _tenant_owner(db, tenant.id)
    if owner is None or not owner.email:
        return
    contact = _contact_label(conversation)
    try:
        send_billing_email(
            to_email=owner.email,
            subject=f"Omitel no pudo enviar una respuesta a {contact}",
            title="WhatsApp no entregó la respuesta automática",
            paragraphs=[
                f"El chat con {contact} se quedó sin la respuesta de la IA.",
                f"Motivo: {reason}",
                "Revisa la vinculación de WhatsApp. El chat sigue en el panel para que respondas tú.",
            ],
            cta_label="Abrir el panel",
            cta_url=settings.panel_base_url,
            footer="Omitel · Aviso de envío de WhatsApp.",
        )
    except Exception:
        log.warning("No se pudo avisar por correo el fallo de envío tenant=%s", tenant.id, exc_info=True)


def _run_classification(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    profile: Optional[TenantProfile],
) -> Optional[dict]:
    try:
        return classify_inbound_message(
            _turn_text(message),
            business_name=tenant.business_name,
        )
    except Exception:
        log.exception("Error clasificando mensaje conv=%s", conversation.id)
        return None


def _process_classify_only(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    session: WhatsAppSession,
    profile: Optional[TenantProfile],
) -> bool:
    """Solo etiqueta interesado / no interesado — sin cerrar venta ni charlar."""
    quota_ok, _, _, quota_err = check_daily_classify_quota(db, tenant)
    if not quota_ok:
        log.warning("Clasificación quota tenant=%s: %s", tenant.id, quota_err)
        _publish_quota_error(tenant, conversation.id, quota_err or "Límite diario")
        return True

    classification = _run_classification(
        db, tenant=tenant, conversation=conversation, message=message, profile=profile
    )
    if classification is None:
        return True

    category = classification.get("category", "duda")
    log.info(
        "IA classify-only tenant=%s conv=%s category=%s",
        tenant.id,
        conversation.id,
        category,
    )

    if category == "ruido":
        return True

    if category == "opt_out":
        register_opt_out(db, tenant=tenant, conversation=conversation)
        try:
            send_text_message(
                db,
                tenant=tenant,
                session=session,
                conversation=conversation,
                text=OPT_OUT_REPLY,
                source=MessageSource.BOT.value,
            )
        except Exception:
            log.exception("Error enviando opt_out conv=%s", conversation.id)
        increment_daily_classify_count(tenant.id)
        return True

    _close_on_interest(
        db,
        tenant=tenant,
        conversation=conversation,
        session=session,
        message=message,
        category=category,
        send_farewell=False,
    )

    increment_daily_classify_count(tenant.id)
    publish_conversation_updated(tenant.id, conversation)
    return True


def _process_qualify(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    session: WhatsAppSession,
    profile: Optional[TenantProfile],
    classification: Optional[dict] = None,
    used_gemini: bool = False,
) -> bool:
    """Saluda, responde dudas y clasifica interés — el humano cierra la venta."""
    classification = classification or _run_classification(
        db, tenant=tenant, conversation=conversation, message=message, profile=profile
    )
    if classification is None:
        return True

    category = classification.get("category", "duda")
    log.info(
        "IA qualify tenant=%s conv=%s category=%s",
        tenant.id,
        conversation.id,
        category,
    )

    if category == "ruido" and not _client_is_waiting_on_us(db, conversation.id, message):
        return True

    if category == "opt_out":
        register_opt_out(db, tenant=tenant, conversation=conversation)
        try:
            send_text_message(
                db,
                tenant=tenant,
                session=session,
                conversation=conversation,
                text=OPT_OUT_REPLY,
                source=MessageSource.BOT.value,
            )
        except Exception:
            log.exception("Error enviando opt_out conv=%s", conversation.id)
        return True

    # El interés de compra lo decide la respuesta de la IA (etapa); aquí solo el «no, gracias».
    win_back = category == "no_interesado" and _first_no(conversation.id)
    if category == "no_interesado" and not win_back and _close_on_interest(
        db,
        tenant=tenant,
        conversation=conversation,
        session=session,
        message=message,
        category=category,
    ):
        return True

    quota_ok, _, _, quota_err = check_daily_reply_quota(db, tenant)
    if not quota_ok:
        log.warning("IA quota tenant=%s: %s", tenant.id, quota_err)
        _publish_quota_error(tenant, conversation.id, quota_err or "Límite diario IA")
        return True

    start_typing(db, session=session, conversation=conversation)
    history = _load_history(db, conversation.id)
    wa_greeted = _whatsapp_business_already_greeted(history)
    is_first_contact = (not any(m.direction == MessageDirection.OUT.value for m in history)) and not wa_greeted
    shortcuts = annotate_sent_shortcuts(get_shortcuts(db, tenant.id), conversation.id)
    flows = plan_for_conversation(db, tenant.id, conversation.id, shortcuts, is_first_contact=is_first_contact)
    products = list_products(db, tenant.id)
    booking = _booking_context(db, tenant=tenant, profile=profile, conversation=conversation, history=history)

    try:
        generated_reply = _generate_without_stalling(
            generate_qualify_reply,
            tenant=tenant,
            profile=profile,
            contact_name=conversation.contact_name,
            history=history,
            is_first_contact=is_first_contact,
            shortcuts=shortcuts,
            booking=booking,
            products=products,
            knowledge=learned_answers_block(db, tenant.id)
            + answer_rules_block(profile.ai_answer_rules, history)
            + orders_prompt_block(db, conversation.id)
            + notes_prompt_block(conversation)
            + returning_block(history)
            + (WIN_BACK_BLOCK if win_back else "")
            + (_WA_GREETING_ALREADY_BLOCK if wa_greeted else "")
            + _team_style(db, tenant.id),
            flows=flows,
        )
    except DeepSeekError as exc:
        log.warning("IA qualify sin respuesta conv=%s: %s", conversation.id, exc)
        generated_reply = None if wa_greeted else _greeting_only(flows)
    if generated_reply is None or not (generated_reply.message.strip() or generated_reply.flow_id):
        return _handle_ai_unavailable(
            db,
            tenant=tenant,
            conversation=conversation,
            message=message,
            session=session,
            is_first_contact=is_first_contact,
        )

    if wa_greeted and generated_reply.message.strip():
        cleaned = _strip_duplicate_welcome(generated_reply.message)
        if cleaned != generated_reply.message:
            generated_reply = replace(generated_reply, message=cleaned)
            log.info("IA omitió saludo duplicado (WhatsApp Business ya saludó) conv=%s", conversation.id)

    increment_daily_reply_count(tenant.id)
    if remember(conversation, generated_reply.notes):
        db.flush()
    delivered = _deliver_reply(
        db,
        tenant=tenant,
        conversation=conversation,
        message=message,
        session=session,
        reply=generated_reply,
        shortcuts=shortcuts,
        booking=booking,
        products=products,
    )
    if delivered:
        confirm_reserved_credits(str(message.id))
    return delivered


def _process_full_reply(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    message: Message,
    session: WhatsAppSession,
    profile: Optional[TenantProfile],
    classification: dict,
    used_gemini: bool = False,
) -> bool:
    category = classification.get("category", "duda")

    if category == "ruido" and not _client_is_waiting_on_us(db, conversation.id, message):
        return True

    if category == "opt_out":
        register_opt_out(db, tenant=tenant, conversation=conversation)
        try:
            send_text_message(
                db,
                tenant=tenant,
                session=session,
                conversation=conversation,
                text=OPT_OUT_REPLY,
                source=MessageSource.BOT.value,
            )
        except Exception:
            log.exception("Error enviando opt_out conv=%s", conversation.id)
        return True

    win_back = category == "no_interesado" and _first_no(conversation.id)
    if category == "no_interesado" and not win_back and _close_on_interest(
        db,
        tenant=tenant,
        conversation=conversation,
        session=session,
        message=message,
        category=category,
    ):
        return True

    quota_ok, _, _, quota_err = check_daily_reply_quota(db, tenant)
    if not quota_ok:
        log.warning("IA quota tenant=%s: %s", tenant.id, quota_err)
        _publish_quota_error(tenant, conversation.id, quota_err or "Límite diario IA")
        return True

    start_typing(db, session=session, conversation=conversation)
    history = _load_history(db, conversation.id)
    wa_greeted = _whatsapp_business_already_greeted(history)
    is_first_contact = (not any(m.direction == MessageDirection.OUT.value for m in history)) and not wa_greeted
    shortcuts = annotate_sent_shortcuts(get_shortcuts(db, tenant.id), conversation.id)
    flows = plan_for_conversation(db, tenant.id, conversation.id, shortcuts, is_first_contact=is_first_contact)
    products = list_products(db, tenant.id)
    booking = _booking_context(db, tenant=tenant, profile=profile, conversation=conversation, history=history)
    try:
        generated_reply = _generate_without_stalling(
            generate_reply,
            tenant=tenant,
            profile=profile,
            contact_name=conversation.contact_name,
            history=history,
            shortcuts=shortcuts,
            booking=booking,
            products=products,
            knowledge=learned_answers_block(db, tenant.id)
            + answer_rules_block(profile.ai_answer_rules, history)
            + orders_prompt_block(db, conversation.id)
            + notes_prompt_block(conversation)
            + returning_block(history)
            + (WIN_BACK_BLOCK if win_back else "")
            + (_WA_GREETING_ALREADY_BLOCK if wa_greeted else "")
            + _team_style(db, tenant.id),
            flows=flows,
        )
    except DeepSeekError as exc:
        log.warning("IA sin respuesta conv=%s: %s", conversation.id, exc)
        generated_reply = None if wa_greeted else _greeting_only(flows)
    if generated_reply is None or not (generated_reply.message.strip() or generated_reply.flow_id):
        return _handle_ai_unavailable(
            db,
            tenant=tenant,
            conversation=conversation,
            message=message,
            session=session,
            is_first_contact=is_first_contact,
        )

    if wa_greeted and generated_reply.message.strip():
        cleaned = _strip_duplicate_welcome(generated_reply.message)
        if cleaned != generated_reply.message:
            generated_reply = replace(generated_reply, message=cleaned)
            log.info("IA omitió saludo duplicado (WhatsApp Business ya saludó) conv=%s", conversation.id)

    increment_daily_reply_count(tenant.id)
    if remember(conversation, generated_reply.notes):
        db.flush()
    delivered = _deliver_reply(
        db,
        tenant=tenant,
        conversation=conversation,
        message=message,
        session=session,
        reply=generated_reply,
        shortcuts=shortcuts,
        booking=booking,
        products=products,
    )
    if delivered:
        confirm_reserved_credits(str(message.id))
    return delivered


def _reserve_ai_credits(
    db: Session,
    *,
    tenant: Tenant,
    conversation: Conversation,
    reservation_key: str,
    amount: int,
    description: str,
) -> bool:
    check = reserve_credits(
        db,
        tenant_id=tenant.id,
        amount=amount,
        description=description,
        reservation_key=reservation_key,
    )
    if check.allowed:
        return True
    handle_credits_exhausted(
        db,
        tenant=tenant,
        conversation=conversation,
        reason=check.reason or "Sin créditos de IA disponibles",
    )
    return False


def _settle_ai_credits(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
) -> None:
    message = db.query(Message).filter(Message.id == message_id, Message.tenant_id == tenant_id).first()
    if message is not None and _already_answered(db, conversation_id, message):
        confirm_reserved_credits(str(message_id))
        return
    refund_reserved_credits(db, tenant_id=tenant_id, reservation_key=str(message_id))


def process_ai_reply(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
) -> bool:
    """Procesa un job de IA y devuelve el crédito si la respuesta no salió."""
    hold_for_pause = False
    try:
        result, hold_for_pause = _process_ai_reply_job(
            db,
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            message_id=message_id,
        )
        return result
    finally:
        if not hold_for_pause:
            try:
                _settle_ai_credits(
                    db,
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                )
            except Exception:
                db.rollback()
                log.exception("No se pudo cerrar la reserva de crédito msg=%s", message_id)


def _process_ai_reply_job(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
) -> tuple[bool, bool]:
    """Procesa un job de IA: clasificar y/o responder según ai_mode del negocio."""
    pause = False
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == tenant_id)
        .first()
    )
    message = (
        db.query(Message)
        .filter(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
            Message.tenant_id == tenant_id,
        )
        .first()
    )
    session = db.query(WhatsAppSession).filter(WhatsAppSession.tenant_id == tenant_id).first()

    if not tenant or not conversation or not message or not session:
        if not message:
            log.warning(
                "IA job sin mensaje conv=%s msg=%s (¿race o mensaje borrado?)",
                conversation_id,
                message_id,
            )
        return True, pause

    if message.direction != MessageDirection.IN.value:
        return True, pause

    def is_target() -> bool:
        return _is_latest_inbound(db, conversation_id, message_id) or _is_textless_opening(
            db, conversation_id, message
        )

    if not should_ai_respond(tenant, conversation):
        reason = ai_block_reason(tenant, conversation) or "desconocido"
        log.info("IA skip conv=%s: %s", conversation_id, reason)
        return True, pause

    # Freno de seguridad de créditos ANTES de invocar Gemini (audio/imagen), clasificadores o DeepSeek.
    # Un audio sin transcripción no puede saltarse este freno: el chat igual pasa a atención humana.
    credit_check = can_process_ai(db, tenant)
    if not credit_check.allowed and not credit_reservation_open(str(message_id)):
        log.warning("IA bloqueada por saldo tenant=%s conv=%s: %s", tenant_id, conversation_id, credit_check.reason)
        handle_credits_exhausted(
            db,
            tenant=tenant,
            conversation=conversation,
            reason=credit_check.reason or "Sin créditos de IA disponibles",
        )
        return True, pause

    if not is_target():
        log.debug("IA skip: hay mensaje más reciente conv=%s", conversation_id)
        return True, pause
    opening = _is_textless_opening(db, conversation_id, message)

    # Chat «nuevo» en Omitel: el asesor pudo llevar la venta en el celular y el historial
    # no llegó por webhook (LID / sync). Hidratar antes de saludar como bienvenida.
    if _is_first_contact(db, conversation_id):
        try:
            from app.application.sync.live_sync_service import import_whatsapp_history_for_ai

            import_whatsapp_history_for_ai(
                db, tenant=tenant, session=session, conversation=conversation
            )
            db.refresh(conversation)
        except Exception:
            log.exception("No se pudo hidratar historial WA conv=%s", conversation_id)

    if _owner_took_over(db, tenant=tenant, conversation=conversation):
        return True, pause
    if not should_ai_respond(tenant, conversation):
        return True, pause

    # «¿Qué diferencia hay?» tras dos pantallazos seguidos: los jobs de las imágenes se saltan
    # porque ya llegó otro mensaje, así que se describe todo lo que el cliente mandó en este turno.
    turn = _client_turn(db, message)
    if any(can_transcribe(item) for item in turn):
        if not _reserve_ai_credits(
            db,
            tenant=tenant,
            conversation=conversation,
            reservation_key=str(message_id),
            amount=MULTIMODAL_CREDIT_COST,
            description="Audio/Imagen Gemini",
        ):
            return True, pause

    used_gemini = False
    for item in turn:
        if can_transcribe(item):
            res = ensure_transcript(db, tenant=tenant, conversation=conversation, message=item)
            if res is not None and res != "":
                used_gemini = True
        elif item.transcript and (is_voice_note(item) or is_image(item)):
            # Audio/imagen ya transcrito en un intento previo de este turno.
            used_gemini = True

    profile = get_or_create_tenant_profile(db, tenant_id)
    classify_mode = is_classify_only(profile)
    if classify_mode and opening:
        return True, pause

    if not opening and not is_respondable_text(text_for_ai(message)):
        if not classify_mode and (is_voice_note(message) or is_image(message)):
            return _handle_unreadable_media(
                db, tenant=tenant, conversation=conversation, message=message, session=session
            ), pause
        log.info("IA skip conv=%s: mensaje no respondible msg=%s", conversation_id, message.id)
        return True, pause

    holding_id = _holding_message_id(message_id)

    if not classify_mode and _already_answered(
        db, conversation_id, message, ignore_message_id=holding_id
    ):
        log.info("IA skip conv=%s: ya respondida msg=%s", conversation_id, message_id)
        return True, pause

    if classify_mode:
        time.sleep(settings.ai_classify_delay_seconds)
    else:
        wait = _seconds_until_client_pauses(db, message)
        if wait > 0:
            # Se vuelve a mirar cuando el cliente haga la pausa, sin ocupar un worker esperando.
            # Si escribe otra cosa antes, este job se salta y responde el del último mensaje.
            from app.application.ai.ai_queue_service import schedule_ai_retry

            schedule_ai_retry(tenant_id, conversation_id, message_id, delay_seconds=wait)
            return True, True

    db.refresh(conversation)
    db.refresh(tenant)
    if not should_ai_respond(tenant, conversation):
        return True, pause
    credit_check = can_process_ai(db, tenant)
    if not credit_check.allowed and not credit_reservation_open(str(message_id)):
        log.warning("IA bloqueada por saldo tras pausa tenant=%s conv=%s", tenant_id, conversation_id)
        handle_credits_exhausted(
            db,
            tenant=tenant,
            conversation=conversation,
            reason=credit_check.reason or "Sin créditos de IA disponibles",
        )
        return True, pause
    if _owner_took_over(db, tenant=tenant, conversation=conversation):
        return True, pause
    if not classify_mode and _step_aside_from_personal_chat(db, tenant=tenant, conversation=conversation):
        return True, pause
    if not classify_mode and _skip_like_a_person(db, tenant=tenant, conversation=conversation, message=message):
        return True, pause
    if not is_target():
        return True, pause
    if not classify_mode and _already_answered(
        db, conversation_id, message, ignore_message_id=holding_id
    ):
        return True, pause

    cost = MULTIMODAL_CREDIT_COST if used_gemini else TEXT_CREDIT_COST
    if not _reserve_ai_credits(
        db,
        tenant=tenant,
        conversation=conversation,
        reservation_key=str(message_id),
        amount=cost,
        description="Audio/Imagen Gemini" if used_gemini else "Respuesta texto DeepSeek",
    ):
        return True, pause

    if classify_mode:
        return _process_classify_only(
            db,
            tenant=tenant,
            conversation=conversation,
            message=message,
            session=session,
            profile=profile,
        ), pause

    # Un sticker de saludo no se clasifica (saldría «ruido»): se contesta como un «hola».
    greeting = {"category": "duda", "reason": "saludo sin texto"} if opening else None

    if is_qualify_mode(profile):
        return _process_qualify(
            db,
            tenant=tenant,
            conversation=conversation,
            message=message,
            session=session,
            profile=profile,
            classification=greeting,
            used_gemini=used_gemini,
        ), pause

    classification = greeting or _run_classification(
        db,
        tenant=tenant,
        conversation=conversation,
        message=message,
        profile=profile,
    )
    if classification is None:
        return True, pause

    log.info(
        "IA classify tenant=%s conv=%s category=%s mode=%s",
        tenant_id,
        conversation_id,
        classification.get("category"),
        resolve_ai_mode(profile),
    )

    return _process_full_reply(
        db,
        tenant=tenant,
        conversation=conversation,
        message=message,
        session=session,
        profile=profile,
        classification=classification,
        used_gemini=used_gemini,
    ), pause
