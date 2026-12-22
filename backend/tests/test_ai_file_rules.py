"""«El personaje de Pan solo va en la opción 3»: las letras pequeñas de cada PDF, y el asesor que
responde una vez para que la IA le confirme al cliente que quedó esperando."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from app.application.ai.ai_shortcut_service import append_shortcuts_instructions
from app.application.outbound.quick_shortcut_service import _normalize
from tests.conftest import requires_db

PAN_RULE = "El personaje de Pan (Dragon Ball) solo está en la Opción 3; en la 1 y la 2 no, por costo adicional."


def test_file_rules_are_saved_and_always_reach_the_ai():
    saved = _normalize(
        [
            {"label": "Infantil", "type": "document", "file_path": "t/infantil.pdf", "content": "x" * 9000, "ai_notes": PAN_RULE},
            {"label": "Vacío", "type": "document", "file_path": "t/otro.pdf", "ai_notes": "Solo para Bogotá"},
        ]
    )
    assert saved[0]["ai_notes"] == PAN_RULE

    prompt = append_shortcuts_instructions("Base", saved)
    assert "Reglas de este archivo (dadas por el dueño, mandan sobre lo demás):\n" + PAN_RULE in prompt
    assert "[Vacío]\nReglas de este archivo" in prompt and "Solo para Bogotá" in prompt
    assert "ni el\narchivo ni sus reglas dicen que ESA opción lo incluye" in prompt


def test_without_rules_the_catalog_reads_as_before():
    saved = _normalize([{"label": "Menú", "type": "document", "file_path": "t/m.pdf", "content": "Pizza $20.000"}])
    assert "ai_notes" not in saved[0]
    prompt = append_shortcuts_instructions("Base", saved)
    assert "[Menú]\nPizza $20.000" in prompt and "Reglas de este archivo (" not in prompt


def _setup(db, *, inbound_ago: timedelta):
    from app.domain.entities import AiQuestion, Conversation, Message, Tenant, WhatsAppSession

    now = datetime.now(timezone.utc)
    tenant = Tenant(
        business_name="Rino", slug=f"rino-{uuid.uuid4().hex[:8]}", ai_global_enabled=True, whatsapp_status="connected"
    )
    db.add(tenant)
    db.flush()
    db.add(WhatsAppSession(tenant_id=tenant.id, instance_name=f"i_{uuid.uuid4().hex[:8]}"))
    conversation = Conversation(tenant_id=tenant.id, contact_phone=f"+57300{uuid.uuid4().int % 10_000_000:07d}")
    db.add(conversation)
    db.flush()
    db.add(
        Message(
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            direction="in",
            source="contact",
            body="¿La opción 2 puede ser de Pan de Dragon Ball?",
            status="received",
            created_at=now - inbound_ago,
        )
    )
    row = AiQuestion(
        tenant_id=tenant.id,
        conversation_id=conversation.id,
        topic="Personaje Pan en la opción 2",
        topic_key=f"pan {uuid.uuid4().hex[:6]}",
        question="¿La opción 2 puede ser de Pan?",
        status="answered",
        answer=PAN_RULE,
        times_asked=1,
        last_asked_at=now - inbound_ago,
    )
    db.add(row)
    db.flush()
    return tenant, conversation, row


@requires_db
def test_owner_answer_goes_back_to_the_waiting_client(monkeypatch):
    from app.application.ai import ai_service
    from app.application.ai.ai_answer_relay_service import relay_target
    from app.domain.entities import Message
    from app.infrastructure.persistence.database import SessionLocal

    monkeypatch.setattr(ai_service, "should_ai_respond", lambda *_a: True)
    with SessionLocal() as db:
        _, conversation, row = _setup(db, inbound_ago=timedelta(minutes=20))
        assert relay_target(db, row) is conversation

        db.add(
            Message(
                tenant_id=row.tenant_id,
                conversation_id=conversation.id,
                direction="out",
                source="agent",
                body="Hola, te cuento que Pan solo va en la opción 3",
                status="sent",
            )
        )
        db.flush()
        assert relay_target(db, row) is None
        db.rollback()


@requires_db
def test_no_message_outside_the_whatsapp_window_or_after_a_no(monkeypatch):
    from app.application.ai import ai_service
    from app.application.ai.ai_answer_relay_service import relay_target
    from app.infrastructure.persistence.database import SessionLocal

    monkeypatch.setattr(ai_service, "should_ai_respond", lambda *_a: True)
    with SessionLocal() as db:
        _, _, old = _setup(db, inbound_ago=timedelta(hours=30))
        assert relay_target(db, old) is None

        _, conversation, row = _setup(db, inbound_ago=timedelta(minutes=5))
        conversation.interest_status = "not_interested"
        assert relay_target(db, row) is None
        db.rollback()


def test_relay_message_keeps_the_owner_answer(monkeypatch):
    from types import SimpleNamespace

    from app.application.ai import ai_answer_relay_service as relay

    captured = {}

    def fake_completion(messages, **_kw):
        captured["messages"] = messages
        return "Te confirmo: Pan va en la Opción 3. ¿Te la separo?"

    monkeypatch.setattr(relay, "chat_completion", fake_completion)
    monkeypatch.setattr(relay, "build_system_prompt", lambda *_a: "Base")
    row = SimpleNamespace(topic="Personaje Pan en la opción 2", answer=PAN_RULE)
    text = relay.compose_relay(SimpleNamespace(profile=None), SimpleNamespace(), [], row)
    assert text.startswith("Te confirmo")
    assert PAN_RULE in captured["messages"][-1]["content"]

    monkeypatch.setattr(relay, "chat_completion", lambda *_a, **_kw: "NO")
    assert relay.compose_relay(SimpleNamespace(profile=None), SimpleNamespace(), [], row) is None


FILES = [
    {"id": "bs", "label": "Baby Shower", "type": "document", "file_path": "t/bs.pdf"},
    {"id": "inf", "label": "Infantil", "type": "document", "file_path": "t/inf.pdf"},
    {"id": "bod", "label": "Bodas", "type": "document", "file_path": "t/bod.pdf"},
]


def _reply(message: str):
    from app.application.ai.ai_shortcut_service import AiGeneratedReply

    return AiGeneratedReply(message=message)


def test_a_promised_pdf_is_attached_when_it_is_clear_which():
    from app.application.ai.ai_shortcut_service import attach_promised_media

    fixed = attach_promised_media(
        _reply("¡Claro! Te envío el PDF de infantil para que veas las opciones."),
        client_text="tienes opciones para fiesta infantil?", products=[], shortcuts=FILES,
    )
    assert fixed.shortcut_id == "inf"

    single = attach_promised_media(
        _reply("Listo, ya te envío."), client_text="me pasas el pdf?", products=[], shortcuts=FILES[:1]
    )
    assert single.shortcut_id == "bs"


def test_a_promised_pdf_without_knowing_which_asks_instead_of_lying():
    from app.application.ai.ai_shortcut_service import attach_promised_media

    fixed = attach_promised_media(
        _reply("¡Con gusto! Te envío el PDF con todas las opciones."),
        client_text="mándame el pdf", products=[], shortcuts=FILES,
    )
    assert fixed.shortcut_id is None
    assert fixed.message == "¡Con gusto! ¿Cuál te envío: Baby Shower, Infantil o Bodas?"


def test_photo_picked_after_asking_which_one_is_attached():
    import uuid
    from types import SimpleNamespace

    from app.application.ai.ai_shortcut_service import attach_promised_media
    from app.application.products.product_service import product_ref

    single = SimpleNamespace(id=uuid.uuid4(), name="Habitación Sencilla", photos=["a.jpg"])
    family = SimpleNamespace(id=uuid.uuid4(), name="Habitación Familiar", photos=["b.jpg"])
    fixed = attach_promised_media(
        _reply("¡Listo! Mira la Sencilla 👇 Son $45.000 la noche para 1 persona."),
        client_text="De una sencilla es para mi solo",
        products=[single, family],
        shortcuts=[],
        recent=(
            "De una sencilla es para mi solo",
            "¡Claro! ¿De cuál quieres ver fotos: Habitación Sencilla o Habitación Familiar? 📸",
            "Puedes enviarme fotos?",
        ),
    )
    assert fixed.photo_ref == product_ref(single)


def test_show_room_without_saying_foto_still_attaches():
    """«Cómo es / mostrar / ver ambas» sin la palabra foto: igual hay que mandar las imágenes."""
    import uuid
    from types import SimpleNamespace

    from app.application.ai.ai_shortcut_service import PHOTOS_ALL, attach_promised_media
    from app.application.products.product_service import product_ref

    single = SimpleNamespace(id=uuid.uuid4(), name="Habitación Sencilla", photos=["a.jpg"])
    family = SimpleNamespace(id=uuid.uuid4(), name="Habitación Familiar", photos=["b.jpg"])
    rooms = [single, family]

    how = attach_promised_media(
        _reply("¡Claro! Mira 👇  La Sencilla tiene cama y colchón nuevos, baño privado."),
        client_text="Como es la habitación porfa",
        products=rooms,
        shortcuts=[],
    )
    assert how.photo_ref == product_ref(single)

    show = attach_promised_media(
        _reply("¡Claro que sí! Mira 👇  ¿Para qué fechas la necesitarías?"),
        client_text="Me puedes mostrar las habitaciones",
        products=rooms,
        shortcuts=[],
    )
    assert show.photo_ref == PHOTOS_ALL

    both = attach_promised_media(
        _reply("¡Claro! Mira 👇"),
        client_text="Puedo ver ambas por favor?",
        products=rooms,
        shortcuts=[],
    )
    assert both.photo_ref == PHOTOS_ALL

    # «¿Tienes fotos?» / «mostrar la habitación» sin decir cuál: preguntar, no mandar todo el catálogo.
    unclear = attach_promised_media(
        _reply("¡Claro! Mira 👇"),
        client_text="¿Tienes fotos?",
        products=rooms,
        shortcuts=[],
    )
    assert unclear.photo_ref is None
    assert "¿De cuál quieres ver fotos" in unclear.message

    video = attach_promised_media(
        _reply("No manejo video por aquí, pero si quieres te comparto fotos de la habitación para que la veas."),
        client_text="Me puedes enviar un video porfa",
        products=rooms,
        shortcuts=[],
        recent=("Para salir 21 bien temprano", "¡Listo! Te recomiendo la Habitación Sencilla"),
    )
    assert video.photo_ref == product_ref(single)


def test_verla_mire_arrow_attaches_first_quoted_machine():
    """«Si me gustaría verla» + «¡Claro! Mire 👇»: adjuntar la máquina que se cotizó primero."""
    import uuid
    from types import SimpleNamespace

    from app.application.ai.ai_shortcut_service import attach_promised_media
    from app.application.products.product_service import product_ref

    ks757 = SimpleNamespace(
        id=uuid.uuid4(),
        name="Fileteadora mecatrónica 5 hilos KANSEW KS757F",
        photos=["ks757.jpg"],
    )
    kt3200 = SimpleNamespace(
        id=uuid.uuid4(),
        name="Fileteadora 5 hilos 320 KINGTER KT-3200",
        photos=["kt3200.jpg"],
    )
    recent = (
        "Si me gustaría verla",
        "Para taller le recomiendo la KANSEW KS757F de 5 hilos, referencia $1.500.000: "
        "es mecatrónica y resistente. Si quiere algo más económico, la KINGTER KT-3200 "
        "de 5 hilos queda en $930.000.",
    )
    fixed = attach_promised_media(
        _reply("¡Claro! Mire 👇"),
        client_text="Si me gustaría verla",
        products=[ks757, kt3200],
        shortcuts=[],
        recent=recent,
    )
    assert fixed.photo_ref == product_ref(ks757)


def test_wrong_kansew_photo_ref_is_corrected_to_named_model():
    """Texto dice KS757F pero photo_ref apunta a otra KANSEW: se corrige al modelo nombrado."""
    import uuid
    from types import SimpleNamespace

    from app.application.ai.ai_shortcut_service import AiGeneratedReply, attach_promised_media
    from app.application.products.product_service import product_ref

    ks757 = SimpleNamespace(
        id=uuid.uuid4(),
        name="Fileteadora mecatrónica 5 hilos KANSEW KS757F",
        photos=["ks757.jpg"],
    )
    plana = SimpleNamespace(
        id=uuid.uuid4(),
        name="Máquina plana electrónica liviana con motor paso a paso KANSEW KS-558D4",
        photos=["plana.jpg"],
    )
    wrong = AiGeneratedReply(
        message="Disculpe la demora. Le paso de nuevo la foto de la fileteadora KANSEW KS757F 👇",
        photo_ref=product_ref(plana),
    )
    fixed = attach_promised_media(
        wrong,
        client_text="Aún no me a llegado la foto delante máquina",
        products=[plana, ks757],
        shortcuts=[],
    )
    assert fixed.photo_ref == product_ref(ks757)


def test_named_model_without_photo_does_not_send_similar_other_brand():
    """KS20U53D (KANSEW) sin foto: no mandar la KINGTER KT-20U53D aunque se parezca."""
    import uuid
    from types import SimpleNamespace

    from app.application.ai.ai_shortcut_service import AiGeneratedReply, attach_promised_media
    from app.application.products.product_service import product_ref

    kansew = SimpleNamespace(
        id=uuid.uuid4(),
        name="Máquina 20U mecatrónica KANSEW KS20U53D",
        photos=[],
    )
    kingter = SimpleNamespace(
        id=uuid.uuid4(),
        name="Zigzadora lubricación manual KINGTER KT-20U53D",
        photos=["kingter.jpg"],
    )
    recent = (
        "puedes pasarme una foto?",
        "La 20U mecatrónica KANSEW KS20U53D está en $1.500.000, plana de uso industrial.",
    )
    # Caso 1: IA promete foto sin photo_ref
    promised = attach_promised_media(
        _reply("Claro, mire 👇"),
        client_text="puedes pasarme una foto?",
        products=[kansew, kingter],
        shortcuts=[],
        recent=recent,
    )
    assert promised.photo_ref is None
    assert "no tiene foto" in promised.message.lower()
    assert "KS20U53D" in promised.message or "KANSEW" in promised.message

    # Caso 2: IA manda photo_ref de la KINGTER por error
    wrong = AiGeneratedReply(
        message="Claro, mire 👇",
        photo_ref=product_ref(kingter),
    )
    fixed = attach_promised_media(
        wrong,
        client_text="puedes pasarme una foto?",
        products=[kansew, kingter],
        shortcuts=[],
        recent=recent,
    )
    assert fixed.photo_ref is None
    assert "no tiene foto" in fixed.message.lower()


def test_singer_catalog_request_does_not_send_other_brands():
    """Pidió catálogo Singer + photo_ref=todas: solo Singer, nunca KANSEW/JACK."""
    import uuid
    from types import SimpleNamespace

    from app.application.ai.ai_shortcut_service import (
        AiGeneratedReply,
        attach_promised_media,
        brand_photos_ref,
        parse_brand_photos_ref,
    )
    from app.application.products.product_service import product_ref

    singer_a = SimpleNamespace(id=uuid.uuid4(), name="Máquina familiar Singer M1505", photos=["s1.jpg"])
    singer_b = SimpleNamespace(id=uuid.uuid4(), name="Fileteadora Singer S0105", photos=["s2.jpg"])
    kansew = SimpleNamespace(id=uuid.uuid4(), name="Cortadora vertical KANSEW", photos=["k.jpg"])
    jack = SimpleNamespace(id=uuid.uuid4(), name="Plana electrónica JACK A4C", photos=["j.jpg"])
    catalog = [kansew, jack, singer_a, singer_b]

    # Caso real Costuras: la IA puso "todas" y salieron KANSEW/JACK primero.
    fixed = attach_promised_media(
        AiGeneratedReply(
            message=(
                "¡Claro! Le comparto las Singer que tenemos 👇\n"
                "Familiares: M1505. Fileteadoras: S0105."
            ),
            photo_ref="todas",
        ),
        client_text="para ver los catálogos de la máquina Singer de coser",
        products=catalog,
        shortcuts=[],
    )
    assert parse_brand_photos_ref(fixed.photo_ref) == "singer"
    assert fixed.photo_ref == brand_photos_ref("singer")

    # Sin photo_ref pero con 👇: igual se limita a Singer.
    inferred = attach_promised_media(
        _reply("¡Claro! Le comparto las Singer 👇"),
        client_text="quiero ver el catálogo Singer",
        products=catalog,
        shortcuts=[],
    )
    assert parse_brand_photos_ref(inferred.photo_ref) == "singer"

    # photo_ref de otra marca: se corrige a Singer.
    wrong = attach_promised_media(
        AiGeneratedReply(message="Le paso Singer 👇", photo_ref=product_ref(kansew)),
        client_text="catálogo Singer por favor",
        products=catalog,
        shortcuts=[],
    )
    assert wrong.photo_ref != product_ref(kansew)
    assert parse_brand_photos_ref(wrong.photo_ref) == "singer" or wrong.photo_ref in {
        product_ref(singer_a),
        product_ref(singer_b),
    }


def test_payment_arrow_does_not_attach_room_photos():
    import uuid
    from types import SimpleNamespace

    from app.application.ai.ai_shortcut_service import attach_promised_media

    single = SimpleNamespace(id=uuid.uuid4(), name="Habitación Sencilla", photos=["a.jpg"])
    fixed = attach_promised_media(
        _reply("¡Perfecto! Aquí te va 👇  Cuando hagas el pago, mándanos el comprobante."),
        client_text="Listo quiero separar",
        products=[single],
        shortcuts=[],
    )
    assert fixed.photo_ref is None


def test_asking_for_all_photos_sends_every_product():
    import uuid
    from types import SimpleNamespace

    from app.application.ai.ai_shortcut_service import PHOTOS_ALL, attach_promised_media, parse_ai_reply

    single = SimpleNamespace(id=uuid.uuid4(), name="Habitación Sencilla", photos=["a.jpg"])
    family = SimpleNamespace(id=uuid.uuid4(), name="Habitación Familiar", photos=["b.jpg"])
    fixed = attach_promised_media(
        _reply("¡Claro! Mira 👇"),
        client_text="Muéstrame todas las fotos de habitación en general",
        products=[single, family],
        shortcuts=[],
    )
    assert fixed.photo_ref == PHOTOS_ALL

    parsed = parse_ai_reply(
        '{"message":"¡Claro! Mira 👇","photo_ref":"todas"}', valid_ids=frozenset(), valid_photo_refs=frozenset({"x"})
    )
    assert parsed.photo_ref == PHOTOS_ALL
    assert parse_ai_reply('{"message":"Hola","photo_ref":"todas"}', valid_ids=frozenset()).photo_ref is None


def test_all_photos_go_out_again_when_asked_but_not_on_a_retry(monkeypatch):
    from app.application.ai import ai_shortcut_service as svc

    reply = svc.AiGeneratedReply(message="Mira 👇", photo_ref=svc.PHOTOS_ALL)
    monkeypatch.setattr(svc, "photos_sent_at", lambda conv, ref: None)
    assert svc.wants_photos_again("muéstrame todas las fotos", reply, conversation_id="c", asked_at=100.0)
    monkeypatch.setattr(svc, "photos_sent_at", lambda conv, ref: 150.0)
    assert not svc.wants_photos_again("muéstrame todas las fotos", reply, conversation_id="c", asked_at=100.0)


def test_promising_rates_does_not_attach_the_payment_image():
    from app.application.ai.ai_shortcut_service import infer_promised_shortcut

    nequi = [{
        "id": "pay", "label": "Pago Nequi", "type": "image", "image_path": "t/nequi.jpg",
        "content": "Imagen para pagar la reserva por Nequi al 316 921 0372",
        "send_when": "Cuando el cliente ya quiere separar o pregunta cómo pagar.",
    }]
    message = "Cuéntame qué fechas tienes en mente y cuántas personas serían. Con eso te paso las tarifas."
    assert infer_promised_shortcut(message, "Hola, me gustaría saber si pudiste evaluar la propuesta", nequi) is None
    assert infer_promised_shortcut("Listo, te paso los datos para pagar 👇", "¿cómo te pago?", nequi) == "pay"


def test_a_written_price_is_not_mistaken_for_a_file():
    from app.application.ai.ai_shortcut_service import attach_promised_media

    reply = _reply("Aquí tienes: la opción 2 vale $450.000 e incluye 2 recreadores.")
    assert attach_promised_media(reply, client_text="cuanto vale la 2", products=[], shortcuts=FILES) == reply


def test_abono_question_does_not_resend_service_pdf():
    """Rino: «¿hay que dejar abono?» → texto sí; PDF de animación no."""
    from app.application.ai.ai_shortcut_service import AiGeneratedReply, attach_promised_media

    animacion = {
        "id": "ae76",
        "label": "animacion infantil",
        "type": "document",
        "file_path": "t/anim.pdf",
        "file_name": "ANIMACION INFANTIL 2026_compressed.pdf",
    }
    baby = {
        "id": "b785",
        "label": "baby shower",
        "type": "document",
        "file_path": "t/baby.pdf",
    }
    conditions = {
        "id": "cond",
        "label": "Condiciones de reserva",
        "type": "text",
        "content": "Para separar se pide abono de $40.000",
    }
    shortcuts = [animacion, baby, conditions]

    # Caso real: IA pone shortcut_id del PDF al responder el abono.
    with_pdf = attach_promised_media(
        AiGeneratedReply(
            message="Sí, para separar se pide un abono de $40.000 y el saldo el día del evento.",
            shortcut_id="ae76",
        ),
        client_text="¿Tendría que dejar algún abono?",
        products=[],
        shortcuts=shortcuts,
    )
    assert with_pdf.shortcut_id is None
    assert "40.000" in with_pdf.message

    # «De cuanto el abono» tampoco debe inferir el PDF por la palabra animación en el texto.
    inferred = attach_promised_media(
        _reply(
            "Para la opción 1 de animación el abono es de $20.000. Te lo envío 👇"
        ),
        client_text="De cuanto el abono",
        products=[],
        shortcuts=shortcuts,
    )
    assert inferred.shortcut_id is None

    # Si pide el PDF explícito, sí se puede adjuntar.
    wants_pdf = attach_promised_media(
        AiGeneratedReply(message="Claro, te paso el portafolio 👇", shortcut_id="ae76"),
        client_text="mándame el pdf de animación otra vez",
        products=[],
        shortcuts=shortcuts,
    )
    assert wants_pdf.shortcut_id == "ae76"


def test_resend_request_sends_the_real_pdf_not_its_file_name():
    """Rino, Normely: pidió el PDF otra vez y la IA escribió «📄 portafolio.pdf» sin adjuntarlo."""
    from app.application.ai.ai_shortcut_service import (
        AiGeneratedReply,
        attach_promised_media,
        without_copied_file_marker,
    )

    portfolio = {
        "id": "rev",
        "label": "revelacion de genero",
        "type": "document",
        "file_path": "t/rev.pdf",
        "file_name": "REVELACION DE GENERO PORTAFOLIO_compressed.pdf",
        "already_sent": True,
    }
    copied = (
        "Tranquila, Normely, aquí te lo vuelvo a enviar 😊\n\n"
        "📄 REVELACION DE GENERO PORTAFOLIO_compressed.pdf\n\n"
        "Cuando lo revises, mándame el pantallazo."
    )
    fixed = attach_promised_media(
        AiGeneratedReply(message=copied),
        client_text="Me lo pueden volver a enviar por favor se me borró",
        products=[],
        shortcuts=[portfolio],
    )
    assert fixed.shortcut_id == "rev"
    cleaned = without_copied_file_marker(fixed.message)
    assert "📄" not in cleaned
    assert ".pdf" not in cleaned
    assert "Tranquila, Normely" in cleaned

    again = attach_promised_media(
        AiGeneratedReply(message="Perdón, Normely. Ya te lo reenvío de nuevo."),
        client_text="??",
        products=[],
        shortcuts=[portfolio],
    )
    assert again.shortcut_id == "rev"


def test_resend_uses_the_last_pdf_of_any_chat_not_only_one_business(monkeypatch):
    from app.application.ai import ai_shortcut_service as svc

    shortcuts = [
        {"id": "baby", "label": "baby shower", "type": "document", "file_name": "Baby Shower.pdf"},
        {"id": "adult", "label": "adultos", "type": "document", "file_name": "Sonido y luces 2026.pdf"},
    ]
    monkeypatch.setattr(svc, "last_sent_document_name", lambda db, conversation_id: "Sonido y luces 2026.pdf")
    monkeypatch.setattr(svc, "flow_document_shortcuts", lambda db, tenant_id: [])
    assert (
        svc.resolve_document_resend(
            None,
            tenant_id="t",
            conversation_id="c",
            client_text="me lo pueden volver a enviar",
            shortcuts=shortcuts,
        )
        == "adult"
    )
    assert (
        svc.resolve_document_resend(
            None,
            tenant_id="t",
            conversation_id="c",
            client_text="reenviame el de baby shower",
            shortcuts=shortcuts,
        )
        == "baby"
    )

    monkeypatch.setattr(
        svc,
        "flow_document_shortcuts",
        lambda db, tenant_id: [
            {
                "id": "flowdoc:assets/t/plan.pdf",
                "type": "document",
                "file_name": "PLAN HD FDS.pdf",
                "label": "PLAN HD FDS.pdf",
            }
        ],
    )
    monkeypatch.setattr(svc, "last_sent_document_name", lambda db, conversation_id: "PLAN HD FDS.pdf")
    assert (
        svc.resolve_document_resend(
            None,
            tenant_id="t",
            conversation_id="c",
            client_text="no me llegó",
            shortcuts=[],
        )
        == "flowdoc:assets/t/plan.pdf"
    )


def test_file_without_text_never_shows_json_to_the_client():
    from app.application.ai.ai_shortcut_service import ATTACHMENT_ONLY_TEXT, parse_ai_reply

    raw = '{"message":"","shortcut_id":"b3c6","book_slot":null,"stage":"interesado","missing":"","chosen":"","notes":null,"order":null}'
    reply = parse_ai_reply(raw, valid_ids=frozenset({"b3c6"}))
    assert reply.shortcut_id == "b3c6" and reply.message == ATTACHMENT_ONLY_TEXT
    assert "{" not in reply.message


def test_empty_json_counts_as_no_reply_not_as_text():
    from app.application.ai.ai_shortcut_service import parse_ai_reply

    reply = parse_ai_reply('{"message":"","shortcut_id":"inventado","stage":"interesado"}', valid_ids=frozenset())
    assert reply.message == ""


def test_free_theme_is_not_a_free_pass_for_special_requests():
    from app.application.ai.ai_shortcut_service import _CATALOG_BLOCK

    assert "temática libre" in _CATALOG_BLOCK and "costo adicional" in _CATALOG_BLOCK
