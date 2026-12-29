"""Logo que sale en la cotización y el recibo. Se guarda como PNG del negocio."""

from __future__ import annotations

import uuid
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

LOGO_DIR = Path(__file__).resolve().parents[3] / "static" / "quote-logos"
MAX_LOGO_BYTES = 1_500_000
MAX_LOGO_SIDE = 800


class LogoError(ValueError):
    pass


def logo_file(tenant_id: uuid.UUID) -> Path:
    return LOGO_DIR / f"{tenant_id}.png"


def save_logo(tenant_id: uuid.UUID, raw: bytes) -> str:
    if not raw:
        raise LogoError("Sube el logo en PNG o JPG.")
    if len(raw) > MAX_LOGO_BYTES:
        raise LogoError("El logo pesa demasiado. Usa una imagen de menos de 1,5 MB.")
    try:
        image = Image.open(BytesIO(raw))
        image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise LogoError("Ese archivo no es una imagen. Usa PNG o JPG.") from exc
    if image.format not in {"PNG", "JPEG", "WEBP"}:
        raise LogoError("El logo tiene que ser PNG, JPG o WEBP.")
    image = image.convert("RGBA")
    image.thumbnail((MAX_LOGO_SIDE, MAX_LOGO_SIDE))
    LOGO_DIR.mkdir(parents=True, exist_ok=True)
    path = logo_file(tenant_id)
    image.save(path, format="PNG")
    return str(path)


def delete_logo(tenant_id: uuid.UUID) -> None:
    path = logo_file(tenant_id)
    if path.exists():
        path.unlink()


def logo_path_if_present(tenant_id: uuid.UUID, stored: str) -> str:
    path = logo_file(tenant_id)
    if stored and path.is_file():
        return str(path)
    return ""
