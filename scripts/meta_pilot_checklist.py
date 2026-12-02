#!/usr/bin/env python3
"""Estado del piloto Meta Cloud API (local o servidor). No imprime secretos."""

from __future__ import annotations

import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def _load_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _ok(label: str, good: bool, detail: str = "") -> None:
    mark = "OK" if good else "FALTA"
    extra = f" — {detail}" if detail else ""
    print(f"[{mark}] {label}{extra}")


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    env = {**_load_dotenv(root / ".env"), **os.environ}

    app_id = (env.get("META_APP_ID") or "").strip()
    secret = (env.get("META_APP_SECRET") or "").strip()
    verify = (env.get("META_WEBHOOK_VERIFY_TOKEN") or "").strip()
    sys_token = (env.get("META_SYSTEM_USER_TOKEN") or "").strip()
    public = (env.get("APP_PUBLIC_URL") or "http://localhost:8000").rstrip("/")
    staging = (env.get("STAGING_DOMAIN") or "staging.omitel.net").strip()
    bypass = (env.get("META_PILOT_BYPASS_PLAN") or "").lower() in ("1", "true", "yes")

    print("=== Piloto Meta Omitel ===")
    _ok("META_APP_ID", bool(app_id), app_id or "vacío")
    _ok("META_APP_SECRET", bool(secret), "configurado" if secret else "vacío (POST webhook 401 en prod)")
    _ok("META_WEBHOOK_VERIFY_TOKEN", bool(verify), "configurado" if verify else "vacío")
    _ok("META_SYSTEM_USER_TOKEN", bool(sys_token), "opcional / por tenant")
    _ok("META_PILOT_BYPASS_PLAN", True, "on" if bypass else "off (hace falta Blindado)")

    challenge = "pilot_check"
    qs = urllib.parse.urlencode(
        {
            "hub.mode": "subscribe",
            "hub.verify_token": verify or "missing",
            "hub.challenge": challenge,
        }
    )
    for label, base in (
        ("local/public", public),
        ("staging host", f"https://{staging}"),
    ):
        url = f"{base}/webhooks/meta?{qs}"
        try:
            with urllib.request.urlopen(url, timeout=8) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                _ok(f"Webhook GET ({label})", body == challenge, f"{resp.status} {body[:40]!r}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:80]
            _ok(f"Webhook GET ({label})", False, f"HTTP {exc.code} {detail}")
        except Exception as exc:  # noqa: BLE001
            _ok(f"Webhook GET ({label})", False, str(exc)[:80])

    print()
    print("Siguiente (Meta dashboard, app Omitel):")
    print("  1) Paso 3 — Verificación del negocio")
    print("  2) App Review (whatsapp_business_management + messaging) + publicar")
    print("  3) Tech Provider / Embedded Signup (multi-cliente)")
    print("  4) DNS A staging.omitel.net → IP del server + recargar Caddy")
    print("  5) Webhook piloto → https://staging.omitel.net/webhooks/meta")
    print("  6) Número real + System User token → panel Blindado / POST /whatsapp/meta/connect")
    print("  7) E2E: mensaje in → respuesta → out Cloud API")
    return 0


if __name__ == "__main__":
    sys.exit(main())
