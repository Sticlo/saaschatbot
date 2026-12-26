"""Revisa cada minuto lo que el cliente notaría si se cae (base de datos, Redis, colas, workers)
y avisa al dev antes de que alguien se queje."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Optional

from sqlalchemy import text
from sqlalchemy.exc import TimeoutError as SATimeoutError

from app.application.monitoring.dev_alerts import alert_dev
from app.config import settings
from app.infrastructure.cache.redis_client import get_redis, redis_ping
from app.infrastructure.persistence.database import SessionLocal

log = logging.getLogger(__name__)

WATCHDOG_INTERVAL_SECONDS = 60
INFRA_ALERT_THROTTLE_SECONDS = 600

_thread: Optional[threading.Thread] = None
_stop = threading.Event()


def _check_postgres() -> None:
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except SATimeoutError as exc:
        alert_dev(
            "watchdog:db_pool",
            "La API se quedó sin conexiones a Postgres",
            f"{str(exc)[:300]}\nPostgres puede estar bien: algún endpoint retiene conexiones "
            "(normalmente esperando a Evolution). El panel y las respuestas IA están fallando.",
            severity="critical",
            throttle_seconds=INFRA_ALERT_THROTTLE_SECONDS,
        )
    except Exception as exc:
        alert_dev(
            "watchdog:postgres",
            "Postgres no responde",
            f"{type(exc).__name__}: {str(exc)[:300]}\nEl panel y las respuestas IA están fallando.",
            severity="critical",
            throttle_seconds=INFRA_ALERT_THROTTLE_SECONDS,
        )


def _check_queues_and_workers() -> None:
    from app.application.ai.ai_queue_service import AI_DELAYED_QUEUE, AI_REPLY_QUEUE, ai_worker_is_alive
    from app.application.workers.queue_service import INBOUND_WEBHOOK_QUEUE, webhook_worker_is_alive
    from app.application.workers.worker_runtime import count_active_workers

    client = get_redis()
    ai_depth = int(client.llen(AI_REPLY_QUEUE))
    webhook_depth = int(client.llen(INBOUND_WEBHOOK_QUEUE))
    delayed = int(client.zcard(AI_DELAYED_QUEUE))

    if ai_depth > settings.ops_ai_queue_alert_threshold:
        alert_dev(
            "watchdog:ai_queue",
            "Cola de respuestas IA atrasada",
            f"{ai_depth} respuestas esperando (reintentos programados: {delayed}).\n"
            "Los clientes están esperando más de lo normal: sube workers de IA o revisa DeepSeek.",
            severity="warning",
        )
    if webhook_depth > settings.ops_webhook_queue_alert_threshold:
        alert_dev(
            "watchdog:webhook_queue",
            "Cola de mensajes entrantes atrasada",
            f"{webhook_depth} webhooks sin procesar. Los mensajes tardan en aparecer en el panel.",
            severity="warning",
        )

    if settings.embed_workers_in_api:
        ai_alive = ai_worker_is_alive()
        webhook_alive = webhook_worker_is_alive()
    else:
        ai_alive = count_active_workers("ai") + count_active_workers("all") > 0
        webhook_alive = count_active_workers("webhook") + count_active_workers("all") > 0
    if not ai_alive:
        alert_dev(
            "watchdog:no_ai_workers",
            "No hay workers de IA vivos",
            f"Nadie está contestando chats. Cola IA: {ai_depth}. Revisa `docker compose ps` / logs del worker ai.",
            severity="critical",
            throttle_seconds=INFRA_ALERT_THROTTLE_SECONDS,
        )
    if not webhook_alive:
        alert_dev(
            "watchdog:no_webhook_workers",
            "No hay workers de webhooks vivos",
            f"Los mensajes entrantes no se procesan. Cola: {webhook_depth}.",
            severity="critical",
            throttle_seconds=INFRA_ALERT_THROTTLE_SECONDS,
        )


def _check_whatsapp_gateway() -> None:
    from app.application.whatsapp.whatsapp_health_service import gateway_is_reachable

    key = "watchdog:gateway_failures"
    client = get_redis()
    if gateway_is_reachable():
        client.delete(key)
        return
    failures = client.incr(key)
    client.expire(key, WATCHDOG_INTERVAL_SECONDS * 5)
    if failures >= 2:
        alert_dev(
            "watchdog:whatsapp_gateway",
            "Evolution (WhatsApp) no responde",
            "Ningún negocio está recibiendo ni enviando mensajes. Revisa `docker compose ps` y los logs de evolution.",
            severity="critical",
            throttle_seconds=INFRA_ALERT_THROTTLE_SECONDS,
        )


# El respaldo sale una vez al día: más de 26 h sin uno bueno ya es una falla.
BACKUP_MAX_AGE_SECONDS = 26 * 3600
BACKUP_ALERT_THROTTLE_SECONDS = 6 * 3600


def _read_backup_status(directory: Path) -> dict[str, int]:
    status: dict[str, int] = {}
    try:
        lines = (directory / "status.env").read_text().splitlines()
    except OSError:
        return status
    for line in lines:
        key, _, value = line.partition("=")
        if value.strip().isdigit():
            status[key.strip()] = int(value.strip())
    return status


def backup_problems(directory: Path, now: Optional[float] = None) -> list[str]:
    """Qué parte del respaldo diario no está saliendo; vacío si todo va bien o no hay carpeta montada."""
    if not directory.is_dir():
        return []
    now = now if now is not None else time.time()
    status = _read_backup_status(directory)
    newest_dump = max((p.stat().st_mtime for p in directory.glob("*.dump")), default=0)
    last_dump = max(status.get("LAST_DUMP_OK", 0), newest_dump)
    problems = []
    if now - last_dump > BACKUP_MAX_AGE_SECONDS:
        problems.append("No hay copia de las bases de datos en más de 26 horas.")
    if not status:
        return problems
    checks = [
        ("LAST_FILES_OK", "No se respaldaron las fotos, catálogos y archivos de chats."),
        ("LAST_RESTORE_OK", "La prueba de restauración falló: la última copia podría no servir."),
    ]
    if status.get("OFFSITE_ENABLED") == 1:
        checks.append(("LAST_OFFSITE_OK", "La copia cifrada fuera del servidor no se subió."))
    for key, message in checks:
        if now - status.get(key, 0) > BACKUP_MAX_AGE_SECONDS:
            problems.append(message)
    return problems


# Avisar antes de que el kernel mate un proceso. El droplet tiene ~3,8 GiB.
# Linux mueve a swap páginas quietas aunque todavía quede RAM. Ese swap solo,
# sin que baje la memoria disponible, no es una emergencia.
MEM_AVAILABLE_ALERT_KB = 250 * 1024
SWAP_USED_ALERT_KB = 400 * 1024
SWAP_ALERT_MAX_AVAILABLE_KB = 700 * 1024
SWAP_FULL_ALERT_RATIO = 0.75
REDIS_MEMORY_ALERT_RATIO = 0.85


def _read_meminfo_kb() -> dict[str, int]:
    values: dict[str, int] = {}
    try:
        lines = Path("/proc/meminfo").read_text().splitlines()
    except OSError:
        return values
    for line in lines:
        key, _, rest = line.partition(":")
        number = rest.strip().split(" ", 1)[0]
        if number.isdigit():
            values[key] = int(number)
    return values


def memory_problems(meminfo_kb: dict[str, int], redis_info: dict) -> list[str]:
    """Motivos para avisar por RAM, swap o Redis. Vacío si no hay lectura o todo va holgado."""
    problems: list[str] = []
    available = meminfo_kb.get("MemAvailable")
    if available is not None and available < MEM_AVAILABLE_ALERT_KB:
        problems.append(f"RAM libre: {available // 1024} MB (aviso bajo {MEM_AVAILABLE_ALERT_KB // 1024} MB).")
    swap_total = meminfo_kb.get("SwapTotal")
    swap_free = meminfo_kb.get("SwapFree")
    if swap_total and swap_free is not None:
        swap_used = max(0, swap_total - swap_free)
        swap_full = swap_used >= int(swap_total * SWAP_FULL_ALERT_RATIO)
        ram_tight = available is not None and available < SWAP_ALERT_MAX_AVAILABLE_KB
        if swap_full or (swap_used > SWAP_USED_ALERT_KB and ram_tight):
            problems.append(
                f"Swap en uso: {swap_used // 1024} MB de {swap_total // 1024} MB."
            )
    used = int(redis_info.get("used_memory") or 0)
    ceiling = int(redis_info.get("maxmemory") or 0)
    if ceiling <= 0 and used > 0:
        problems.append(f"Redis sin tope de memoria (used_memory {used // (1024 * 1024)} MB, maxmemory 0).")
    elif ceiling > 0 and used >= int(ceiling * REDIS_MEMORY_ALERT_RATIO):
        problems.append(
            f"Redis usa {used // (1024 * 1024)} MB de {ceiling // (1024 * 1024)} MB "
            f"({REDIS_MEMORY_ALERT_RATIO:.0%} del tope)."
        )
    return problems


def _check_memory() -> None:
    redis_info: dict = {}
    try:
        redis_info = get_redis().info("memory")
    except Exception:
        log.warning("Watchdog no pudo leer la memoria de Redis", exc_info=True)
    problems = memory_problems(_read_meminfo_kb(), redis_info)
    if problems:
        alert_dev(
            "watchdog:memory",
            "La memoria del servidor está justa",
            "\n".join(problems) + "\nRevisa `free -m` y `docker stats` antes de un OOM kill.",
            severity="critical",
            throttle_seconds=INFRA_ALERT_THROTTLE_SECONDS,
        )


def _check_backups() -> None:
    if not settings.backup_status_dir:
        return
    problems = backup_problems(Path(settings.backup_status_dir))
    if problems:
        alert_dev(
            "watchdog:backups",
            "Los respaldos diarios están fallando",
            "\n".join(problems) + "\nRevisa: docker compose logs backup",
            severity="critical",
            throttle_seconds=BACKUP_ALERT_THROTTLE_SECONDS,
        )


def run_checks() -> None:
    _check_postgres()
    try:
        _check_backups()
    except Exception:
        log.warning("Watchdog no pudo revisar los respaldos", exc_info=True)
    try:
        _check_memory()
    except Exception:
        log.warning("Watchdog no pudo revisar la memoria", exc_info=True)
    if not redis_ping():
        alert_dev(
            "watchdog:redis",
            "Redis no responde",
            "Colas, rate limit y sesiones revocadas dependen de Redis: las respuestas IA están detenidas.",
            severity="critical",
            throttle_seconds=INFRA_ALERT_THROTTLE_SECONDS,
        )
        return
    try:
        _check_queues_and_workers()
    except Exception:
        log.warning("Watchdog no pudo revisar colas", exc_info=True)
    try:
        _check_whatsapp_gateway()
    except Exception:
        log.warning("Watchdog no pudo revisar Evolution", exc_info=True)


def _loop() -> None:
    while not _stop.wait(WATCHDOG_INTERVAL_SECONDS):
        try:
            run_checks()
        except Exception:
            log.warning("Watchdog de salud falló", exc_info=True)


def start_health_watchdog() -> None:
    global _thread
    if not settings.is_production() or (_thread and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="health-watchdog", daemon=True)
    _thread.start()


def stop_health_watchdog() -> None:
    _stop.set()
