"""Reglas de temporada con fecha. Al pasar el último día, la IA deja de verlas."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

from app.application.appointments.appointment_service import BOGOTA

_MONTHS = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)
_DATED = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2})\s+a\s+(\d{4}-\d{2}-\d{2})\s*\|\s*(.+?)\s*$",
    re.IGNORECASE,
)
_MONTH_WORDS = "|".join(_MONTHS)
_MONTH_INDEX = {name: index for index, name in enumerate(_MONTHS, start=1)}
_SPOKEN = re.compile(
    rf"^\s*del\s+(\d{{1,2}})\s+de\s+({_MONTH_WORDS})\s+de\s+(\d{{4}})"
    rf"\s+al\s+(\d{{1,2}})\s+de\s+({_MONTH_WORDS})\s+de\s+(\d{{4}})\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_TEMPORARY = re.compile(
    rf"\b(temporada|navidad|a[nñ]o nuevo|semana santa|vacaciones|"
    rf"esta semana|este mes|este fin de semana|fin de a[nñ]o)\b"
    rf"|\bhasta\b"
    rf"|\b(en|durante)\s+({_MONTH_WORDS})\b"
    rf"|\bdel\s+\d{{1,2}}(?:\s+de\s+(?:{_MONTH_WORDS}))?.{{0,40}}\bal\b",
    re.IGNORECASE,
)
_KEEP_FOREVER = re.compile(
    r"\b(desde ahora|siempre|para siempre|de ahora en adelante|ya no|quita|elimina|"
    r"vuelve|como estaba|como antes|como lo ten[ií]a)\b",
    re.IGNORECASE,
)


def today_in_bogota(now: Optional[datetime] = None) -> date:
    local = (now or datetime.now(BOGOTA)).astimezone(BOGOTA)
    return local.date()


def _spoken_date(day: str, month: str, year: str) -> Optional[date]:
    try:
        return date(int(year), _MONTH_INDEX[month.lower()], int(day))
    except (KeyError, ValueError):
        return None


def parse_dated_line(line: str) -> Optional[tuple[date, date, str]]:
    text = line or ""
    match = _DATED.match(text)
    if match:
        try:
            start = date.fromisoformat(match.group(1))
            end = date.fromisoformat(match.group(2))
        except ValueError:
            return None
        body = match.group(3).strip()
    else:
        spoken = _SPOKEN.match(text)
        if not spoken:
            return None
        start = _spoken_date(spoken.group(1), spoken.group(2), spoken.group(3))
        end = _spoken_date(spoken.group(4), spoken.group(5), spoken.group(6))
        body = spoken.group(7).strip()
        if start is None or end is None:
            return None
    if end < start or not body:
        return None
    return start, end, body


def spoken_season_line(start: date, end: date, body: str) -> str:
    return f"Del {format_day(start)} al {format_day(end)}: {body}"


def spoken_season_text(text: str) -> str:
    """Lo que el dueño lee: fechas en palabras, no en código."""
    lines: list[str] = []
    for line in (text or "").splitlines():
        parsed = parse_dated_line(line)
        if parsed:
            lines.append(spoken_season_line(*parsed))
        elif line.strip():
            lines.append(line.rstrip())
    return "\n".join(lines)


def active_seasonal_rules(text: str, today: Optional[date] = None) -> str:
    """Deja las reglas sin fecha y las que incluyen hoy. Las vencidas no llegan a la IA."""
    day = today or today_in_bogota()
    kept: list[str] = []
    for line in (text or "").splitlines():
        parsed = parse_dated_line(line)
        if parsed is None:
            if line.strip():
                kept.append(line.rstrip())
            continue
        start, end, body = parsed
        if start <= day <= end and body:
            kept.append(spoken_season_line(start, end, body))
    return "\n".join(kept)


def looks_temporary(message: str) -> bool:
    text = " ".join((message or "").split())
    if not text or _KEEP_FOREVER.search(text):
        return False
    return bool(_TEMPORARY.search(text))


def new_season_lines(before: str, after: str) -> list[str]:
    previous = {line.strip() for line in (before or "").splitlines() if line.strip()}
    return [line.strip() for line in (after or "").splitlines() if line.strip() and line.strip() not in previous]


def dropped_season_lines(before: str, after: str) -> list[str]:
    current = {line.strip() for line in (after or "").splitlines() if line.strip()}
    return [line.strip() for line in (before or "").splitlines() if line.strip() and line.strip() not in current]


def format_day(value: date) -> str:
    return f"{value.day} de {_MONTHS[value.month - 1]} de {value.year}"


def season_note(before: str, after: str) -> str:
    ranges = []
    for line in new_season_lines(spoken_season_text(before), spoken_season_text(after)):
        parsed = parse_dated_line(line)
        if parsed:
            ranges.append(parsed)
    if not ranges:
        return ""
    start = min(item[0] for item in ranges)
    end = max(item[1] for item in ranges)
    return "Cuando pase esa fecha, vuelve solo lo de siempre."


def temporary_change_problem(
    message: str,
    *,
    current_season: str,
    fields: dict[str, str],
    answers: list,
    products: list,
) -> str:
    """Un pedido de temporada no puede pisar precios, reglas ni respuestas de siempre."""
    if not looks_temporary(message):
        return ""
    permanent = [key for key in fields if key != "seasonal_rules"]
    if permanent or answers or products:
        return (
            "Ese cambio es de una temporada, así que no lo dejo en lo de siempre. "
            "Dime hasta qué día aplica y lo guardo solo para esas fechas."
        )
    season = spoken_season_text(fields.get("seasonal_rules") or "")
    current_season = spoken_season_text(current_season)
    if not season:
        return "¿Hasta qué día aplica? Si no hay fecha, cuando pase la temporada seguiría igual."
    if dropped_season_lines(current_season, season):
        return "No quité las otras temporadas. Si quieres quitar una, dímelo así."
    fresh = new_season_lines(current_season, season)
    if not fresh or any(parse_dated_line(line) is None for line in fresh):
        return "¿Hasta qué día aplica? Necesito el primer y el último día para que en enero vuelva solo."
    return ""
