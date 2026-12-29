"""La cotización formal la arma y la envía el negocio desde el cotizador. La IA del chat no manda el PDF."""

from __future__ import annotations

import uuid
from typing import Any, Optional


def quote_ai_tools() -> list[dict]:
    return []


def quote_tools_block(tools: list[dict]) -> str:
    return ""


def run_quote_tool(
    tenant_id: uuid.UUID,
    name: str,
    args: dict[str, Any],
    *,
    conversation_id: Optional[uuid.UUID] = None,
) -> str:
    if name != "crear_cotizacion":
        return "Esa acción no existe."
    return "La cotización en PDF la envía el negocio desde el cotizador. Dile el precio y lo que incluye en el mensaje."
