"""WhatsApp Cloud API (Graph) — envío de texto/media y descarga de media entrante."""

from __future__ import annotations

import base64
import logging
from typing import Any, Optional

import httpx

from app.config import settings

log = logging.getLogger(__name__)


class MetaCloudAPIError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


def _graph_base() -> str:
    version = (settings.meta_graph_api_version or "v21.0").strip().lstrip("/")
    base = (settings.meta_graph_api_base or "https://graph.facebook.com").rstrip("/")
    return f"{base}/{version}"


def _auth_headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }


def _digits_recipient(recipient: str) -> str:
    import re

    raw = (recipient or "").strip()
    if "@" in raw:
        raw = raw.split("@", 1)[0]
    return re.sub(r"\D", "", raw)


class MetaCloudAPIClient:
    def send_text(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        to: str,
        text: str,
        quoted_wamid: str = "",
    ) -> dict:
        body: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": _digits_recipient(to),
            "type": "text",
            "text": {"preview_url": False, "body": text},
        }
        if quoted_wamid:
            body["context"] = {"message_id": quoted_wamid}
        return self._post_messages(phone_number_id, access_token, body)

    def send_image_b64(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        to: str,
        data_b64: str,
        mimetype: str,
        filename: str = "image.jpg",
        caption: str = "",
    ) -> dict:
        media_id = self.upload_media(
            phone_number_id=phone_number_id,
            access_token=access_token,
            data_b64=data_b64,
            mimetype=mimetype,
            filename=filename,
        )
        body: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "to": _digits_recipient(to),
            "type": "image",
            "image": {"id": media_id},
        }
        if caption:
            body["image"]["caption"] = caption
        return self._post_messages(phone_number_id, access_token, body)

    def send_document_b64(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        to: str,
        data_b64: str,
        mimetype: str,
        filename: str,
        caption: str = "",
    ) -> dict:
        media_id = self.upload_media(
            phone_number_id=phone_number_id,
            access_token=access_token,
            data_b64=data_b64,
            mimetype=mimetype,
            filename=filename or "file.bin",
        )
        doc: dict[str, Any] = {"id": media_id, "filename": filename or "file.bin"}
        if caption:
            doc["caption"] = caption
        body = {
            "messaging_product": "whatsapp",
            "to": _digits_recipient(to),
            "type": "document",
            "document": doc,
        }
        return self._post_messages(phone_number_id, access_token, body)

    def send_audio_b64(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        to: str,
        data_b64: str,
        mimetype: str = "audio/ogg",
        filename: str = "audio.ogg",
    ) -> dict:
        media_id = self.upload_media(
            phone_number_id=phone_number_id,
            access_token=access_token,
            data_b64=data_b64,
            mimetype=mimetype,
            filename=filename,
        )
        body = {
            "messaging_product": "whatsapp",
            "to": _digits_recipient(to),
            "type": "audio",
            "audio": {"id": media_id},
        }
        return self._post_messages(phone_number_id, access_token, body)

    def send_template(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        to: str,
        template_name: str,
        language_code: str = "es",
        components: Optional[list[dict]] = None,
    ) -> dict:
        tpl: dict[str, Any] = {
            "name": template_name,
            "language": {"code": language_code},
        }
        if components:
            tpl["components"] = components
        body = {
            "messaging_product": "whatsapp",
            "to": _digits_recipient(to),
            "type": "template",
            "template": tpl,
        }
        return self._post_messages(phone_number_id, access_token, body)

    def mark_as_read(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        message_id: str,
    ) -> dict:
        body = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        }
        return self._post_messages(phone_number_id, access_token, body)

    def upload_media(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        data_b64: str,
        mimetype: str,
        filename: str,
    ) -> str:
        raw = base64.b64decode(data_b64)
        url = f"{_graph_base()}/{phone_number_id}/media"
        files = {
            "file": (filename or "file.bin", raw, mimetype or "application/octet-stream"),
            "messaging_product": (None, "whatsapp"),
            "type": (None, mimetype or "application/octet-stream"),
        }
        try:
            with httpx.Client(timeout=60.0) as client:
                response = client.post(
                    url,
                    headers={"Authorization": f"Bearer {access_token}"},
                    files=files,
                )
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudo subir media a Meta: {exc}") from exc
        data = self._parse_json(response)
        media_id = str(data.get("id") or "")
        if not media_id:
            raise MetaCloudAPIError("Meta no devolvió id de media", response.status_code, data)
        return media_id

    def download_media(
        self,
        *,
        media_id: str,
        access_token: str,
    ) -> tuple[bytes, str]:
        """Devuelve (bytes, mime_type)."""
        meta_url = f"{_graph_base()}/{media_id}"
        try:
            with httpx.Client(timeout=60.0) as client:
                meta_resp = client.get(meta_url, headers=_auth_headers(access_token))
                meta = self._parse_json(meta_resp)
                download_url = str(meta.get("url") or "")
                mime = str(meta.get("mime_type") or "application/octet-stream")
                if not download_url:
                    raise MetaCloudAPIError("Meta no devolvió URL de media", meta_resp.status_code, meta)
                file_resp = client.get(
                    download_url,
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                if file_resp.status_code >= 400:
                    raise MetaCloudAPIError(
                        f"Descarga de media falló ({file_resp.status_code})",
                        file_resp.status_code,
                    )
                return file_resp.content, mime
        except MetaCloudAPIError:
            raise
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudo descargar media de Meta: {exc}") from exc

    def get_phone_number(
        self,
        *,
        phone_number_id: str,
        access_token: str,
    ) -> dict:
        url = f"{_graph_base()}/{phone_number_id}"
        params = {
            "fields": "display_phone_number,verified_name,quality_rating,status,is_on_biz_app,platform_type"
        }
        try:
            with httpx.Client(timeout=20.0) as client:
                response = client.get(
                    url,
                    headers=_auth_headers(access_token),
                    params=params,
                )
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudo consultar el número en Meta: {exc}") from exc
        return self._parse_json(response)

    def exchange_embedded_signup_code(self, *, code: str) -> str:
        """Cambia el code de Embedded Signup por un access token del negocio del cliente."""
        if not settings.meta_app_id or not settings.meta_app_secret:
            raise MetaCloudAPIError("Faltan META_APP_ID o META_APP_SECRET para Embedded Signup")
        url = f"{_graph_base()}/oauth/access_token"
        params = {
            "client_id": settings.meta_app_id,
            "client_secret": settings.meta_app_secret,
            "code": code,
        }
        try:
            with httpx.Client(timeout=20.0) as client:
                response = client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudo canjear el código de Meta: {exc}") from exc
        data = self._parse_json(response)
        token = str(data.get("access_token") or "")
        if not token:
            raise MetaCloudAPIError("Meta no devolvió access_token al canjear el código", response.status_code, data)
        return token

    def register_phone_number(self, *, phone_number_id: str, access_token: str, pin: str) -> dict:
        """Registra el número en Cloud API. El PIN queda como verificación en dos pasos."""
        pin = (pin or "").strip()
        if len(pin) != 6 or not pin.isdigit():
            raise MetaCloudAPIError("El PIN de registro de WhatsApp debe tener 6 dígitos")
        url = f"{_graph_base()}/{phone_number_id}/register"
        try:
            with httpx.Client(timeout=30.0) as client:
                response = client.post(
                    url,
                    headers=_auth_headers(access_token),
                    json={"messaging_product": "whatsapp", "pin": pin},
                )
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudo registrar el número en Cloud API: {exc}") from exc
        return self._parse_json(response)

    def list_waba_phone_numbers(self, *, waba_id: str, access_token: str) -> list[dict]:
        """Números del WABA. En convivencia el registro puede devolver solo el waba_id."""
        url = f"{_graph_base()}/{waba_id}/phone_numbers"
        params = {"fields": "id,display_phone_number,status,is_on_biz_app,platform_type"}
        try:
            with httpx.Client(timeout=20.0) as client:
                response = client.get(url, headers=_auth_headers(access_token), params=params)
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudieron consultar los números del WABA: {exc}") from exc
        data = self._parse_json(response)
        rows = data.get("data") if isinstance(data.get("data"), list) else []
        return [row for row in rows if isinstance(row, dict)]

    def request_smb_app_sync(self, *, phone_number_id: str, access_token: str, sync_type: str) -> dict:
        """Pide contactos o historial de la app. Meta solo acepta cada sync_type una vez."""
        url = f"{_graph_base()}/{phone_number_id}/smb_app_data"
        try:
            with httpx.Client(timeout=30.0) as client:
                response = client.post(
                    url,
                    headers=_auth_headers(access_token),
                    json={"messaging_product": "whatsapp", "sync_type": sync_type},
                )
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudo pedir la sincronización de WhatsApp Business: {exc}") from exc
        return self._parse_json(response)

    def subscribe_waba_to_app(
        self,
        *,
        waba_id: str,
        access_token: str,
        coexistence: bool = False,
    ) -> dict:
        """Suscribe la app Omitel al WABA del cliente para recibir mensajes en el webhook."""
        fields = "messages"
        if coexistence:
            fields = "messages,history,smb_app_state_sync,smb_message_echoes,account_update"
        url = f"{_graph_base()}/{waba_id}/subscribed_apps"
        try:
            with httpx.Client(timeout=20.0) as client:
                response = client.post(
                    url,
                    headers={"Authorization": f"Bearer {access_token}"},
                    data={"subscribed_fields": fields},
                )
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudo suscribir el WABA: {exc}") from exc
        return self._parse_json(response)

    def create_message_template(self, *, waba_id: str, access_token: str, payload: dict) -> dict:
        """Crea una plantilla en el WABA del cliente (Graph API: POST /{waba_id}/message_templates)."""
        url = f"{_graph_base()}/{waba_id}/message_templates"
        try:
            with httpx.Client(timeout=30.0) as client:
                response = client.post(url, headers=_auth_headers(access_token), json=payload)
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudo crear la plantilla en Meta: {exc}") from exc
        return self._parse_json(response)

    def _post_messages(self, phone_number_id: str, access_token: str, body: dict) -> dict:
        url = f"{_graph_base()}/{phone_number_id}/messages"
        try:
            with httpx.Client(timeout=30.0) as client:
                response = client.post(url, headers=_auth_headers(access_token), json=body)
        except httpx.HTTPError as exc:
            raise MetaCloudAPIError(f"No se pudo enviar por Cloud API: {exc}") from exc
        return self._parse_json(response)

    def _parse_json(self, response: httpx.Response) -> dict:
        try:
            data = response.json()
        except Exception:
            data = {"raw": response.text[:500]}
        if response.status_code >= 400:
            err = data.get("error") if isinstance(data, dict) else None
            if isinstance(err, dict):
                msg = err.get("message") or err.get("error_user_msg") or str(err)
            else:
                msg = f"Meta Cloud API error {response.status_code}"
            log.warning("Meta Cloud API %s: %s", response.status_code, msg)
            raise MetaCloudAPIError(str(msg), response.status_code, data)
        if not isinstance(data, dict):
            return {"data": data}
        return data


meta_cloud_client = MetaCloudAPIClient()
