"""
connector/service.py — Main service: scheduler + signal handling + optional web UI.

Cross-platform: SIGTERM is not available on Windows; guarded accordingly.
"""
from __future__ import annotations

import logging
import signal
import sys
import threading

import schedule

log = logging.getLogger(__name__)

_shutdown = threading.Event()
_IS_WINDOWS = sys.platform == "win32"


def _signal_handler(sig, frame):
    log.info("Received signal %s — shutting down gracefully", signal.Signals(sig).name)
    _shutdown.set()


def run(cfg: dict) -> None:
    from connector import database as db

    # Register signals — SIGTERM not available on Windows
    signal.signal(signal.SIGINT, _signal_handler)
    if not _IS_WINDOWS:
        signal.signal(signal.SIGTERM, _signal_handler)

    # Initialise DB
    db.initialise()

    interval = int(cfg.get("sync", {}).get("interval_seconds", 60))
    log.info("Sync interval: %ds", interval)

    # Run once immediately at startup
    _safe_sync(cfg)

    # Schedule recurring syncs
    schedule.every(interval).seconds.do(_safe_sync, cfg)

    # Start web UI in a daemon thread if enabled
    web_cfg = cfg.get("web", {})
    if web_cfg.get("enabled", True):
        _start_web(cfg)

    log.info("Service running — press Ctrl+C to stop")
    while not _shutdown.is_set():
        schedule.run_pending()
        _shutdown.wait(timeout=1)

    log.info("Service stopped")


def _safe_sync(cfg: dict) -> None:
    """Run sync, catching all exceptions so the scheduler keeps running."""
    from connector.sync import run_sync
    try:
        run_sync(cfg)
    except Exception as exc:
        log.exception("Unhandled exception in sync: %s", exc)


def _start_web(cfg: dict) -> None:
    from connector.web import create_app
    web_cfg = cfg.get("web", {})
    app = create_app(cfg)

    def _run_flask():
        app.run(
            host=web_cfg.get("host", "0.0.0.0"),
            port=int(web_cfg.get("port", 5000)),
            debug=False,
            use_reloader=False,
        )

    t = threading.Thread(target=_run_flask, daemon=True, name="web-ui")
    t.start()
    log.info(
        "Web UI listening on http://%s:%s",
        web_cfg.get("host", "0.0.0.0"),
        web_cfg.get("port", 5000),
    )
