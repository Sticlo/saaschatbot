"""La IA del chat arma la cotización formal y, si puede, manda el PDF."""

from __future__ import annotations

import base64
import uuid
from typing import Any, Optional

from app.application.billing.plan_service import quotes_allowed
from app.application.products.product_service import list_products
from app.application.sales import document_service
from app.application.sales.document_service import QuoteError
from app.application.sales.quote_assist import apply_catalog
from app.application.whatsapp.whatsapp_service import send_document_data_message
from app.application.whatsapp.whatsapp_status import can_send_whatsapp
from app.domain.entities import Conversation, Tenant, WhatsAppSession
from app.domain.entities.enums import MessageSource
from app.infrastructure.persistence.database import SessionLocal


def quote_ai_tools() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": "crear_cotizacion",
                "description": (
                    "Crea la cotización formal en PDF con el logo y el nombre del negocio. "
                    "Úsala cuando el cliente pida una cotización, una propuesta o el precio por escrito. "
                    "Cada línea lleva el precio del inventario o el que el negocio ya confirmó. No inventes precios. "
                    "El nombre de la línea es solo el producto o servicio: sin 'le vendí', sin la cantidad y sin el precio."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "client_name": {"type": "string", "description": "Nombre del cliente"},
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "name": {"type": "string"},
                                    "qty": {"type": "integer"},
                                    "unit_price_cop": {"type": "integer"},
                                },
                                "required": ["name", "unit_price_cop"],
                            },
                        },
                        "notes": {"type": "string"},
                    },
                    "required": ["client_name", "items"],
                },
            },
        }
    ]


def quote_tools_block(tools: list[dict]) -> str:
    if not any((tool.get("function") or {}).get("name") == "crear_cotizacion" for tool in tools):
        return ""
    return (
        "\n\nEl negocio puede enviar cotizaciones formales en PDF.\n"
        "- Si el cliente pide cotización, propuesta o el precio por escrito, usa crear_cotizacion.\n"
        "- Si nombran un producto del inventario, usa el nombre exacto y el precio de ese producto, también si lo dicen por una parte del nombre o por el código.\n"
        "- Pon solo precios del inventario o precios que ya estén confirmados en el chat. Si falta un precio, pídelo antes de crear la cotización.\n"
        "- Si la herramienta dice que el PDF ya salió, confírmale al cliente que ahí va la cotización. No inventes otro total."
    )


def run_quote_tool(
    tenant_id: uuid.UUID,
    name: str,
    args: dict[str, Any],
    *,
    conversation_id: Optional[uuid.UUID] = None,
) -> str:
    if name != "crear_cotizacion":
        return "Esa acción no existe."
    with SessionLocal() as db:
        tenant = db.get(Tenant, tenant_id)
        if tenant is None or not quotes_allowed(db, tenant):
            return "Este plan no incluye cotizaciones formales."
        try:
            items = apply_catalog(args.get("items") or [], list_products(db, tenant.id))
            row = document_service.create_quote(
                db,
                tenant,
                {
                    "client_name": args.get("client_name") or "",
                    "items": items,
                    "notes": args.get("notes") or "",
                    "conversation_id": str(conversation_id) if conversation_id else None,
                    "valid_days": 8,
                },
            )
            db.commit()
            db.refresh(row)
        except (QuoteError, LookupError) as exc:
            db.rollback()
            return str(exc)
        sent = _send_quote(db, tenant, row.id, conversation_id)
        total = f"${int(row.total_cop or 0):,}".replace(",", ".")
        if sent:
            return f"Cotización {row.number} enviada en PDF. Total {total}."
        return (
            f"Cotización {row.number} quedó lista en el cotizador, total {total}. "
            "El PDF no salió por WhatsApp; el negocio la envía desde el cotizador."
        )


def _send_quote(db, tenant: Tenant, document_id: uuid.UUID, conversation_id: Optional[uuid.UUID]) -> bool:
    if conversation_id is None:
        return False
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.tenant_id == tenant.id)
        .first()
    )
    session = db.query(WhatsAppSession).filter(WhatsAppSession.tenant_id == tenant.id).first()
    if conversation is None or session is None:
        return False
    ok, _reason = can_send_whatsapp(tenant.whatsapp_status)
    if not ok:
        return False
    try:
        raw, filename = document_service.document_pdf(db, tenant, document_id)
        send_document_data_message(
            db,
            tenant=tenant,
            session=session,
            conversation=conversation,
            data_b64=base64.b64encode(raw).decode("ascii"),
            mimetype="application/pdf",
            file_name=filename,
            caption="Te comparto la cotización.",
            source=MessageSource.BOT.value,
        )
        row = document_service.get_document(db, tenant.id, document_id)
        document_service.mark_sent(db, row)
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False
