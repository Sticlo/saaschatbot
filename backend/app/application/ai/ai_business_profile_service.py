from __future__ import annotations

_ANSWER_LABELS: tuple[tuple[str, str], ...] = (
    ("industry", "Rubro"),
    ("products_services", "Qué vende u ofrece"),
    ("target_customer", "A quién le vende"),
    ("price_range", "Precios de referencia"),
    ("location_hours", "Ubicación y horario"),
    ("delivery_info", "Envíos y entregas"),
    ("payment_methods", "Cómo le pagan"),
    ("promotions", "Promociones"),
    ("tone", "Tono de comunicación"),
    ("restrictions", "No debe decir ni prometer"),
)


def build_ai_system_prompt_from_answers(*, business_name: str, answers: dict) -> str:
    name = (business_name or "el negocio").strip()
    tone = str(answers.get("tone") or "").lower()
    treatment = (
        "(trata siempre al cliente de usted, nunca de tú)" if "usted" in tone else "(tú)"
    )
    parts = [
        f"Eres el asistente de ventas por WhatsApp de {name}.",
        f"Responde en español colombiano, cercano y profesional {treatment}.",
        "Mensajes cortos (1-3 párrafos breves), sin listas largas.",
        "Objetivo: que el cliente compre, reserve o agende: resuelve sus dudas, recomiéndale lo que le sirve y llévalo al siguiente paso.",
        "No inventes precios, plazos, números de pago ni promesas que no estén en el contexto del negocio.",
        "Si te falta un dato concreto, no inventes y no digas que lo confirmas con el equipo, con un grupo ni con un sistema: cierra con el siguiente paso de venta («se la apartamos», «le pasamos cómo pagar»).",
    ]
    context: list[str] = []
    for key, label in _ANSWER_LABELS:
        value = str(answers.get(key) or "").strip()
        if value:
            context.append(f"- {label}: {value}")
    if context:
        parts.extend(["", "Contexto del negocio:", *context])
    return "\n".join(parts)


def business_summary_lines(*, business_name: str, answers: dict) -> list[str]:
    lines: list[str] = []
    for key, label in _ANSWER_LABELS:
        value = str(answers.get(key) or "").strip()
        if value:
            lines.append(f"{label}: {value}")
    payments = str(answers.get("payment_methods") or "").strip()
    if payments:
        lines.append(f"Cómo le pagan: {payments}")
    if not lines:
        return [f"Aún no has contado mucho sobre {business_name or 'tu negocio'}."]
    return lines
