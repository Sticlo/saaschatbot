"""Lee lo que el dueño manda en «Probar mi IA» como si fuera un cliente: audio, foto, video o archivo."""
from __future__ import annotations

import base64
import io
import logging
import zipfile
from dataclasses import dataclass
from xml.etree import ElementTree

from app.application.ai.ai_service import UNREADABLE_AUDIO_REPLY, UNREADABLE_IMAGE_REPLY
from app.config import settings
from app.infrastructure.ai import gemini_client

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 16 * 1024 * 1024
UNREADABLE_VIDEO_REPLY = "No me cargó bien el video 🙈 ¿Me cuentas qué estás buscando?"
UNREADABLE_DOCUMENT_REPLY = "No pude abrir bien el archivo 🙈 ¿Me cuentas qué necesitas?"


class TrialMediaError(Exception):
    pass


@dataclass
class TrialMedia:
    kind: str
    heard: str
    unreadable_reply: str = ""


def _caption(text: str) -> str:
    from app.application.ai.prompt_guard import visible_text

    return " ".join(visible_text(text).split())[:1000]


def _join(heard: str, caption: str) -> str:
    from app.application.ai.prompt_guard import visible_text

    return " ".join(visible_text(part) for part in (heard, caption) if visible_text(part)).strip()


def _sniff(data: bytes, filename: str) -> tuple[str, str]:
    name = (filename or "").lower()
    if data.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image", "image/webp"
    if b"ftyp" in data[:32] and any(tag in data[:32] for tag in (b"heic", b"heif", b"mif1")):
        return "image", "image/heic"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio", "audio/webm"
    if data.startswith(b"OggS"):
        return "audio", "audio/ogg"
    if data.startswith(b"ID3") or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio", "audio/mpeg"
    if len(data) > 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"M4A ", b"M4B ", b"mp4a"):
            return "audio", "audio/mp4"
        if name.endswith((".m4a", ".aac")):
            return "audio", "audio/mp4"
        if name.endswith(".mov") or brand == b"qt  ":
            return "video", "video/quicktime"
        return "video", "video/mp4"
    if data.startswith(b"%PDF"):
        return "document", "application/pdf"
    if data.startswith(b"PK"):
        if name.endswith(".docx"):
            return "document", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if name.endswith(".xlsx"):
            return "document", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        raise TrialMediaError("Ese archivo no se puede abrir. Prueba con PDF, Word, Excel, foto o video.")
    if name.endswith((".txt", ".csv")) or _looks_like_text(data):
        return "document", "text/plain" if not name.endswith(".csv") else "text/csv"
    raise TrialMediaError("Ese archivo no se puede abrir. Prueba con audio, foto, video, PDF, Word o Excel.")


def _looks_like_text(data: bytes) -> bool:
    if not data or b"\x00" in data[:200]:
        return False
    try:
        data[:400].decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _limit_for(kind: str) -> int:
    if kind == "audio":
        return int(settings.ai_audio_max_mb * 1024 * 1024)
    if kind == "image":
        return int(settings.ai_image_max_mb * 1024 * 1024)
    return MAX_FILE_BYTES


def _office_text(data: bytes, mime: str) -> str:
    try:
        book = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise TrialMediaError("Ese archivo está dañado.") from exc
    names = set(book.namelist())
    chunks: list[str] = []
    if mime.endswith("wordprocessingml.document"):
        if "word/document.xml" not in names:
            raise TrialMediaError("Ese Word está dañado.")
        raw = book.read("word/document.xml")
        if len(raw) > 2_000_000:
            raise TrialMediaError("Ese archivo es demasiado grande para leerlo.")
        root = ElementTree.fromstring(raw)
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        chunks = ["".join(node.text or "" for node in p.iter(f"{ns}t")) for p in root.iter(f"{ns}p")]
    elif mime.endswith("spreadsheetml.sheet"):
        if "xl/sharedStrings.xml" in names:
            raw = book.read("xl/sharedStrings.xml")
            if len(raw) > 2_000_000:
                raise TrialMediaError("Ese archivo es demasiado grande para leerlo.")
            root = ElementTree.fromstring(raw)
            ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
            chunks = ["".join(node.text or "" for node in item.iter(f"{ns}t")) for item in root.iter(f"{ns}si")]
    text = "\n".join(line.strip() for line in chunks if line and line.strip())
    return text[:4000]


def understand_client_media(filename: str, data: bytes, caption: str = "", claimed_kind: str = "") -> TrialMedia:
    if not data:
        raise TrialMediaError("El archivo está vacío.")
    kind, mime = _sniff(data, filename)
    if claimed_kind == "video" and kind == "audio" and mime in {"audio/webm", "audio/mp4"}:
        kind, mime = "video", "video/webm" if mime == "audio/webm" else "video/mp4"
    elif claimed_kind == "audio" and kind == "video":
        kind, mime = "audio", "audio/mp4" if "quicktime" in mime or mime == "video/mp4" else mime
    if len(data) > _limit_for(kind):
        raise TrialMediaError("Ese archivo pesa demasiado. Prueba con uno más liviano.")
    caption = _caption(caption)
    if kind == "document" and mime in {"text/plain", "text/csv"}:
        text = data.decode("utf-8", errors="replace").strip()[:4000]
        heard = _join(f"(archivo: {text})" if text else "", caption)
        if not heard:
            return TrialMedia(kind, "", UNREADABLE_DOCUMENT_REPLY)
        return TrialMedia(kind, heard)
    if kind == "document" and mime.endswith(("wordprocessingml.document", "spreadsheetml.sheet")):
        text = _office_text(data, mime)
        heard = _join(f"(archivo: {text})" if text else "", caption)
        if not heard:
            return TrialMedia(kind, "", UNREADABLE_DOCUMENT_REPLY)
        return TrialMedia(kind, heard)

    if not gemini_client.is_configured():
        raise TrialMediaError("Ahora no se puede leer audio, fotos ni videos. Escríbelo en texto.")

    encoded = base64.b64encode(data).decode("ascii")
    try:
        if kind == "audio":
            text = gemini_client.transcribe_audio(encoded, mime)
            if not text:
                return TrialMedia(kind, caption, "" if caption else UNREADABLE_AUDIO_REPLY)
            return TrialMedia(kind, _join(f"(nota de voz) {text}", caption))
        if kind == "image":
            text = gemini_client.describe_image(encoded, mime)
            if not text:
                return TrialMedia(kind, caption, "" if caption else UNREADABLE_IMAGE_REPLY)
            return TrialMedia(kind, _join(f"(imagen: {text})", caption))
        if kind == "video":
            text = gemini_client.describe_video(encoded, mime)
            if not text:
                return TrialMedia(kind, caption, "" if caption else UNREADABLE_VIDEO_REPLY)
            return TrialMedia(kind, _join(f"(video: {text})", caption))
        text = gemini_client.describe_document(encoded, mime)
        if not text:
            return TrialMedia(kind, caption, "" if caption else UNREADABLE_DOCUMENT_REPLY)
        return TrialMedia(kind, _join(f"(archivo: {text})", caption))
    except gemini_client.GeminiError as exc:
        log.warning("Probar mi IA no pudo leer %s: %s", kind, exc)
        raise TrialMediaError("No se pudo leer el archivo. Intenta otra vez.") from exc
