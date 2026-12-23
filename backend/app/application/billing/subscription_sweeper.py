from __future__ import annotations

import logging
import threading
from typing import Optional

from app.application.billing.auto_renew_service import process_auto_renewals
from app.application.billing.credit_service import sweep_credit_cycles
from app.application.billing.subscription_service import expire_lapsed_subscriptions
from app.application.platform.daily_radar import send_daily_radar
from app.application.results.monthly_report import send_monthly_reports
from app.application.results.weekly_report import send_weekly_reports
from app.infrastructure.persistence.database import SessionLocal

log = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 900

_thread: Optional[threading.Thread] = None
_stop = threading.Event()


def sweep_billing_and_retention() -> None:
    """Un ciclo del barrido. La sesión sigue abierta mientras corre la retención."""
    from app.application.privacy.retention_service import anonymize_closed_accounts, purge_expired_chat_media

    with SessionLocal() as db:
        renewals = process_auto_renewals(db)
        expired = expire_lapsed_subscriptions(db)
        credits_sweep = sweep_credit_cycles(db)
        purged = purge_expired_chat_media()
        closed = anonymize_closed_accounts(db)
    if any(renewals.values()):
        log.info("Cobro automático: %s", renewals)
    if expired:
        log.info("Suscripciones vencidas marcadas: %s", expired)
    if any(credits_sweep.values()):
        log.info("Ciclos de créditos procesados: %s", credits_sweep)
    if purged or closed:
        log.info("Retención: media purgada=%s cuentas cerradas=%s", purged, closed)


def _loop() -> None:
    while not _stop.is_set():
        try:
            sweep_billing_and_retention()
        except Exception:
            log.exception("Error revisando suscripciones vencidas")
        try:
            with SessionLocal() as db:
                reports = send_monthly_reports(db)
            if reports:
                log.info("Resúmenes mensuales de resultados enviados: %s", reports)
        except Exception:
            log.exception("Error enviando los resúmenes mensuales de resultados")
        try:
            with SessionLocal() as db:
                weekly = send_weekly_reports(db)
            if weekly:
                log.info("Resúmenes semanales enviados: %s", weekly)
        except Exception:
            log.exception("Error enviando los resúmenes semanales")
        try:
            with SessionLocal() as db:
                if send_daily_radar(db):
                    log.info("Radar diario enviado")
        except Exception:
            log.exception("Error enviando el radar diario")
        _stop.wait(SWEEP_INTERVAL_SECONDS)


def start_subscription_sweeper() -> None:
    global _thread
    from app.application.integration.siochat import start_event_sender

    start_event_sender()
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="subscription-sweeper", daemon=True)
    _thread.start()


def stop_subscription_sweeper() -> None:
    from app.application.integration.siochat import stop_event_sender

    stop_event_sender()
    _stop.set()
