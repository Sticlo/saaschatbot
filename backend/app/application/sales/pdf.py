"""PDF de cotización o recibo, con la marca del negocio. No es factura electrónica."""

from __future__ import annotations

from datetime import date, datetime
from io import BytesIO
from typing import Any, Optional

from reportlab.lib.pagesizes import letter
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

INK = (0.12, 0.13, 0.14)
MUTED = (0.38, 0.39, 0.40)
LINE = (0.78, 0.78, 0.76)
RULE = (0.12, 0.13, 0.14)
PAID = (0.11, 0.36, 0.28)


def _plain(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text.encode("latin-1", "replace").decode("latin-1")


def money(amount: int) -> str:
    return "$ " + f"{int(amount):,}".replace(",", ".")


def _date_es(value: Optional[date | datetime | str]) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        value = date.fromisoformat(value[:10])
    elif isinstance(value, datetime):
        value = value.date()
    months = (
        "enero", "febrero", "marzo", "abril", "mayo", "junio",
        "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
    )
    return f"{value.day} de {months[value.month - 1]} de {value.year}"


def render_pdf(document: dict[str, Any], business: dict[str, str]) -> bytes:
    buffer = BytesIO()
    page = canvas.Canvas(buffer, pagesize=letter)
    width, height = letter
    kind = document.get("kind") or "quote"
    title = "RECIBO" if kind == "receipt" else "COTIZACIÓN"
    y = _header(page, width, height, business, title, document.get("number") or "", kind)
    y = _meta(page, width, y, document, kind)
    y = _client(page, y, document, kind)
    y = _items(page, width, height, y, document, business, title, kind)
    y = _total(page, width, y, document, kind)
    _notes(page, width, height, y, document, business, title, kind)
    page.save()
    return buffer.getvalue()


def _header(page, width, height, business: dict[str, str], title: str, number: str, kind: str = "quote") -> float:
    top = height - 16 * mm
    logo = business.get("logo_path") or ""
    text_x = 18 * mm
    if kind == "receipt":
        page.setFillColorRGB(*PAID)
        page.rect(0, height - 4 * mm, width, 4 * mm, fill=1, stroke=0)
    if logo:
        try:
            page.drawImage(
                logo,
                18 * mm,
                height - 32 * mm,
                width=18 * mm,
                height=18 * mm,
                mask="auto",
                preserveAspectRatio=True,
                anchor="c",
            )
            text_x = 40 * mm
        except Exception:
            text_x = 18 * mm
    page.setFillColorRGB(*INK)
    page.setFont("Times-Bold", 16)
    page.drawString(text_x, top - 2 * mm, _plain(business.get("name") or "Negocio")[:42])
    tagline = _plain(business.get("tagline") or "")
    page.setFillColorRGB(*MUTED)
    page.setFont("Times-Italic", 9)
    if tagline:
        page.drawString(text_x, top - 7.5 * mm, tagline[:64])
    page.setFillColorRGB(*(PAID if kind == "receipt" else INK))
    page.setFont("Times-Bold", 14)
    page.drawRightString(width - 18 * mm, top - 2 * mm, title)
    page.setFillColorRGB(*MUTED)
    page.setFont("Times-Roman", 9)
    page.drawRightString(width - 18 * mm, top - 7.5 * mm, _plain(number))
    if kind == "receipt":
        page.setStrokeColorRGB(*PAID)
        page.setLineWidth(0.8)
        page.roundRect(width - 42 * mm, top - 16 * mm, 24 * mm, 6.2 * mm, 1.2 * mm, fill=0, stroke=1)
        page.setFillColorRGB(*PAID)
        page.setFont("Times-Bold", 8)
        page.drawCentredString(width - 30 * mm, top - 14.1 * mm, "PAGADO")
    contact = "  ·  ".join(
        part for part in (
            f"NIT {business.get('nit')}" if business.get("nit") else "",
            business.get("phone") or "",
            business.get("address") or "",
        ) if part
    )
    y = height - (42 * mm if kind == "receipt" else 38 * mm)
    if contact:
        page.setFillColorRGB(*MUTED)
        page.setFont("Times-Roman", 8.5)
        page.drawString(18 * mm, y, _plain(contact)[:108])
        y -= 5 * mm
    if kind == "receipt":
        page.setStrokeColorRGB(*PAID)
        page.setLineWidth(1.4)
        page.line(18 * mm, y, width - 18 * mm, y)
    else:
        page.setStrokeColorRGB(*RULE)
        page.setLineWidth(1)
        page.line(18 * mm, y, width - 18 * mm, y)
        page.setLineWidth(0.3)
        page.line(18 * mm, y - 1.2 * mm, width - 18 * mm, y - 1.2 * mm)
    return y - 10 * mm


def _meta(page, width, y: float, document: dict[str, Any], kind: str) -> float:
    page.setFillColorRGB(*MUTED)
    page.setFont("Times-Roman", 8)
    page.drawString(18 * mm, y, "Fecha")
    page.drawString(78 * mm, y, "Válida hasta" if kind == "quote" else "Pago")
    page.setFillColorRGB(*INK)
    page.setFont("Times-Roman", 10)
    page.drawString(18 * mm, y - 5 * mm, _plain(_date_es(document.get("created_at")) or "Hoy"))
    if kind == "quote":
        until = document.get("valid_until")
        page.drawString(78 * mm, y - 5 * mm, _plain(_date_es(until) if until else "Sin fecha"))
    else:
        page.drawString(78 * mm, y - 5 * mm, _plain(document.get("payment_label") or "Confirmado")[:28])
    return y - 16 * mm


def _client(page, y: float, document: dict[str, Any], kind: str = "quote") -> float:
    page.setFillColorRGB(*MUTED)
    page.setFont("Times-Roman", 8)
    page.drawString(18 * mm, y, "Recibido de" if kind == "receipt" else "Preparada para")
    page.setFillColorRGB(*INK)
    page.setFont("Times-Bold", 12)
    page.drawString(18 * mm, y - 5.5 * mm, _plain(document.get("client_name") or "Cliente")[:60])
    y -= 10.5 * mm
    phone = document.get("client_phone") or ""
    if phone:
        page.setFillColorRGB(*MUTED)
        page.setFont("Times-Roman", 9)
        page.drawString(18 * mm, y, _plain(phone)[:40])
        y -= 5 * mm
    for line in document.get("field_lines") or []:
        label = _plain(line.get("label") or "")
        value = _plain(line.get("value") or "")
        if not value:
            continue
        page.setFillColorRGB(*MUTED)
        page.setFont("Times-Roman", 9)
        page.drawString(18 * mm, y, f"{label}: {value}"[:78] if label else value[:78])
        y -= 4.5 * mm
    annexes = [
        _plain(item.get("label") or item.get("filename") or "")
        for item in (document.get("attachments") or [])
        if item.get("label") or item.get("filename")
    ]
    if annexes:
        page.setFillColorRGB(*MUTED)
        page.setFont("Times-Roman", 9)
        page.drawString(18 * mm, y, ("Anexos: " + ", ".join(annexes))[:90])
        y -= 5 * mm
    return y - 4 * mm


def _new_page(page, width, height, business, title, kind: str = "quote") -> float:
    page.showPage()
    return _header(page, width, height, business, title, "", kind)


def _items(page, width, height, y: float, document: dict[str, Any], business, title, kind: str = "quote") -> float:
    page.setStrokeColorRGB(*RULE)
    page.setLineWidth(0.6)
    page.line(18 * mm, y + 4 * mm, width - 18 * mm, y + 4 * mm)
    page.setFillColorRGB(*INK)
    page.setFont("Times-Bold", 8)
    page.drawString(18 * mm, y, "Descripción")
    page.drawRightString(128 * mm, y, "Cant.")
    page.drawRightString(158 * mm, y, "Valor")
    page.drawRightString(width - 18 * mm, y, "Total")
    page.line(18 * mm, y - 2 * mm, width - 18 * mm, y - 2 * mm)
    y -= 9 * mm
    for item in document.get("items") or []:
        if y < 32 * mm:
            y = _new_page(page, width, height, business, title, kind)
        qty = int(item.get("qty") or 1)
        unit = int(item.get("unit_price_cop") or 0)
        page.setFillColorRGB(*INK)
        page.setFont("Times-Roman", 10)
        page.drawString(18 * mm, y, _plain(item.get("name") or "Ítem")[:52])
        page.drawRightString(128 * mm, y, str(qty))
        page.drawRightString(158 * mm, y, money(unit) if unit else "-")
        page.drawRightString(width - 18 * mm, y, money(qty * unit) if unit else "-")
        detail = _plain(item.get("detail") or "")
        y -= 5 * mm
        if detail:
            page.setFillColorRGB(*MUTED)
            page.setFont("Times-Roman", 8)
            page.drawString(18 * mm, y, detail[:78])
            y -= 5 * mm
        page.setStrokeColorRGB(*LINE)
        page.setLineWidth(0.3)
        page.line(18 * mm, y, width - 18 * mm, y)
        y -= 6 * mm
    return y


def _total(page, width, y: float, document: dict[str, Any], kind: str) -> float:
    label = "Total pagado" if kind == "receipt" else "Total"
    shown = money(document.get("total_cop") or 0) if document.get("total_cop") else _plain(document.get("total_label") or "Por confirmar")
    page.setFillColorRGB(*INK)
    page.setFont("Times-Bold", 12)
    page.drawString(18 * mm, y, label)
    page.drawRightString(width - 18 * mm, y, shown[:32])
    page.setStrokeColorRGB(*RULE)
    page.setLineWidth(0.8)
    page.line(18 * mm, y - 2.5 * mm, width - 18 * mm, y - 2.5 * mm)
    return y - 12 * mm


def _notes(page, width, height, y: float, document: dict[str, Any], business, title, kind: str) -> None:
    notes = _plain(document.get("notes") or "")
    if notes:
        if y < 40 * mm:
            y = _new_page(page, width, height, business, title, kind)
        page.setFillColorRGB(*MUTED)
        page.setFont("Times-Roman", 8)
        page.drawString(18 * mm, y, "Condiciones")
        y -= 5 * mm
        page.setFillColorRGB(*INK)
        page.setFont("Times-Roman", 9)
        while notes:
            page.drawString(18 * mm, y, notes[:100])
            notes = notes[100:]
            y -= 4.5 * mm
            if y < 28 * mm:
                y = _new_page(page, width, height, business, title, kind)
    footer = (
        "Comprobante de pago. No reemplaza la factura electrónica."
        if kind == "receipt"
        else "Propuesta comercial. Los precios valen hasta la fecha indicada. No es una factura."
    )
    page.setFillColorRGB(*MUTED)
    page.setFont("Times-Roman", 7.5)
    page.drawString(18 * mm, 14 * mm, footer)
    name = _plain(business.get("name") or "")
    if name:
        page.drawRightString(width - 18 * mm, 14 * mm, name[:40])


def pdf_filename(document: dict[str, Any]) -> str:
    prefix = "Recibo" if document.get("kind") == "receipt" else "Cotizacion"
    number = "".join(ch for ch in str(document.get("number") or "documento") if ch.isalnum() or ch in "-_")
    return f"{prefix}-{number or 'documento'}.pdf"


pdfmetrics.getFont("Times-Roman")
pdfmetrics.getFont("Times-Bold")
