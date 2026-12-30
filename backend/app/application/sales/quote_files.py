"""Copia de los archivos que quedan pegados a una cotización."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

FILES_DIR = Path(__file__).resolve().parents[3] / "static" / "quote-files"
MAX_FILE_BYTES = 8_000_000
ALLOWED_MIME = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


class QuoteFileError(ValueError):
    pass


def _tenant_dir(tenant_id: uuid.UUID) -> Path:
    return FILES_DIR / str(tenant_id)


def pending_path(tenant_id: uuid.UUID, file_id: uuid.UUID) -> Path:
    return _tenant_dir(tenant_id) / "pending" / str(file_id)


def saved_path(tenant_id: uuid.UUID, document_id: uuid.UUID, attachment_id: uuid.UUID) -> Path:
    return _tenant_dir(tenant_id) / str(document_id) / str(attachment_id)


def sniff_mime(raw: bytes, declared: str = "") -> str:
    declared = (declared or "").split(";")[0].strip().lower()
    if raw.startswith(b"%PDF"):
        return "application/pdf"
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if declared in ALLOWED_MIME:
        return "image/jpeg" if declared == "image/jpg" else declared
    raise QuoteFileError("Ese archivo tiene que ser PDF, JPG, PNG o WEBP.")


def clean_filename(name: str, mime: str) -> str:
    stem = _SAFE_NAME.sub("-", (name or "").strip())[:80].strip("-.")
    ext = ALLOWED_MIME[mime]
    if stem.lower().endswith(ext):
        return stem
    return f"{stem or 'documento'}{ext}"


def save_pending(tenant_id: uuid.UUID, raw: bytes, *, filename: str, mime: str) -> dict:
    if not raw:
        raise QuoteFileError("Sube el archivo del cliente.")
    if len(raw) > MAX_FILE_BYTES:
        raise QuoteFileError("El archivo puede pesar hasta 8 MB.")
    kind = sniff_mime(raw, mime)
    file_id = uuid.uuid4()
    path = pending_path(tenant_id, file_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    meta = path.with_suffix(".json")
    import json

    meta.write_text(json.dumps({"filename": clean_filename(filename, kind), "mime": kind}), encoding="utf-8")
    return {"file_id": str(file_id), "filename": clean_filename(filename, kind), "mime": kind}


def read_pending(tenant_id: uuid.UUID, file_id: uuid.UUID) -> tuple[bytes, str, str]:
    import json

    path = pending_path(tenant_id, file_id)
    meta = path.with_suffix(".json")
    if not path.is_file() or not meta.is_file():
        raise QuoteFileError("Ese archivo ya no está. Súbelo otra vez.")
    info = json.loads(meta.read_text(encoding="utf-8"))
    return path.read_bytes(), str(info.get("filename") or "documento"), str(info.get("mime") or "application/pdf")


def drop_pending(tenant_id: uuid.UUID, file_id: uuid.UUID) -> None:
    path = pending_path(tenant_id, file_id)
    path.unlink(missing_ok=True)
    path.with_suffix(".json").unlink(missing_ok=True)


def store_attachment(
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    raw: bytes,
    *,
    filename: str,
    mime: str,
) -> dict:
    if len(raw) > MAX_FILE_BYTES:
        raise QuoteFileError("El archivo puede pesar hasta 8 MB.")
    kind = sniff_mime(raw, mime)
    attachment_id = uuid.uuid4()
    path = saved_path(tenant_id, document_id, attachment_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {
        "id": str(attachment_id),
        "filename": clean_filename(filename, kind),
        "mime": kind,
    }


def read_attachment(tenant_id: uuid.UUID, document_id: uuid.UUID, attachment_id: uuid.UUID) -> bytes:
    path = saved_path(tenant_id, document_id, attachment_id)
    if not path.is_file():
        raise QuoteFileError("Ese archivo ya no está en la cotización.")
    return path.read_bytes()


def drop_attachment(tenant_id: uuid.UUID, document_id: uuid.UUID, attachment_id: uuid.UUID) -> None:
    saved_path(tenant_id, document_id, attachment_id).unlink(missing_ok=True)


def drop_document_files(tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
    folder = _tenant_dir(tenant_id) / str(document_id)
    if not folder.is_dir():
        return
    for child in folder.iterdir():
        child.unlink(missing_ok=True)
    folder.rmdir()
