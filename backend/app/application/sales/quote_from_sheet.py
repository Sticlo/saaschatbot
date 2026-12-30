"""Arma un cotizador a partir del Excel o CSV que el negocio ya usa."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.application.products.product_import_service import (
    ProductImportError,
    _csv_rows,
    _xlsx_rows,
    file_extension,
    rows_to_items,
)
from app.application.sales.quote_files import MAX_FILE_BYTES
from app.application.sales.quote_profiles import MAX_PRICE_LINES, QuoteError

_SHEET_EXT = {"xlsx", "xlsm", "csv"}


def draft_from_sheet(raw: bytes, filename: str = "") -> dict[str, Any]:
    if not raw:
        raise QuoteError("Sube el Excel de tu tabla de precios.")
    if len(raw) > MAX_FILE_BYTES:
        raise QuoteError("El archivo puede pesar hasta 8 MB.")
    ext = file_extension(filename)
    if ext == "xls":
        raise QuoteError("Guarda el Excel como .xlsx y súbelo otra vez.")
    if ext not in _SHEET_EXT:
        raise QuoteError("Sube un Excel .xlsx con el nombre y el precio.")
    try:
        sheets = _xlsx_rows(raw) if ext != "csv" else [_csv_rows(raw)]
    except ProductImportError as exc:
        raise QuoteError("No pude abrir ese Excel. Guárdalo como .xlsx y súbelo otra vez.") from exc
    except Exception as exc:
        raise QuoteError("No pude abrir ese Excel. Guárdalo como .xlsx y súbelo otra vez.") from exc

    lines: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sheet in sheets:
        for item in rows_to_items(sheet):
            name = " ".join(str(item.get("name") or "").split())[:120]
            price = item.get("price_cop")
            if not name or not isinstance(price, int) or price <= 0:
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            lines.append({"name": name, "unit_price_cop": price})
            if len(lines) >= MAX_PRICE_LINES:
                break
        if len(lines) >= MAX_PRICE_LINES:
            break
    if not lines:
        raise QuoteError("No encontré precios en ese Excel. Pon el nombre en una columna y el precio en otra.")
    stem = Path(filename or "").stem.strip()
    name = " ".join(stem.split())[:80] or "Mi tabla de precios"
    return {
        "name": name,
        "pricing": "table",
        "use_chat": True,
        "notes": "",
        "price_lines": lines,
        "fields": [{"key": "nombre", "label": "Nombre del cliente", "kind": "text", "required": True}],
    }
