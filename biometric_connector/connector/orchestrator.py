"""
connector/orchestrator.py — the service loop.

Schedules per-device, per-flow jobs and drains the command queue. Devices are
independent: each job runs on a thread pool so one offline device never blocks the
others, and a per-job lock prevents a slow run from overlapping its next tick.

Config is re-read from disk at the top of every job, so edits made in the web UI take
effect without a restart.
"""
from __future__ import annotations

import logging
import signal
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import schedule

from config import manager as cfg_mgr
from connector import database as db
from connector.connectors import build_connector
from connector.drivers import build_driver
from connector.engine import attendance, commands, corrections, provisioning, templates

log = logging.getLogger(__name__)

_shutdown = threading.Event()
_IS_WINDOWS = sys.platform == "win32"

_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="flow")
_running: set[str] = set()
_running_lock = threading.Lock()


def _signal_handler(sig, frame):
    log.info("Signal %s — shutting down", signal.Signals(sig).name)
    _shutdown.set()


# ── job dispatch ────────────────────────────────────────────────
def _dispatch(key: str, fn, *args) -> None:
    """Run a job on the pool unless an instance is already in flight."""
    with _running_lock:
        if key in _running:
            log.debug("skip %s — still running", key)
            return
        _running.add(key)

    def _wrapped():
        try:
            fn(*args)
        except Exception as exc:
            log.exception("job %s failed: %s", key, exc)
        finally:
            with _running_lock:
                _running.discard(key)

    _pool.submit(_wrapped)


def _device_flow(device_id: str, flow: str) -> None:
    cfg = cfg_mgr.load()
    device_cfg = cfg_mgr.get_device(cfg, device_id)
    if not device_cfg or not device_cfg.get("enabled", True):
        return
    driver = build_driver(device_cfg)
    connector = build_connector(cfg["hrms"])
    if flow == "attendance":
        attendance.run(driver, connector, cfg)
    elif flow == "provisioning":
        provisioning.run(driver, connector, cfg)
    elif flow == "templates":
        templates.run(driver, connector, cfg)


def _commands_job() -> None:
    commands.drain(cfg_mgr.load())


def _corrections_job() -> None:
    cfg = cfg_mgr.load()
    corrections.run(build_connector(cfg["hrms"]), cfg)


# ── main ────────────────────────────────────────────────────────
def run(cfg: dict) -> None:
    signal.signal(signal.SIGINT, _signal_handler)
    if not _IS_WINDOWS:
        signal.signal(signal.SIGTERM, _signal_handler)

    db.initialise()
    scfg = cfg.get("sync", {})

    # register devices + schedule their enabled flows
    with db.get_connection() as conn:
        for d in cfg_mgr.enabled_devices(cfg):
            db.upsert_device(conn, d["id"], d.get("driver", "zkteco"))

    for d in cfg_mgr.enabled_devices(cfg):
        did = d["id"]
        flows = d.get("flows", {})
        if flows.get("attendance", True):
            iv = int(scfg.get("attendance", {}).get("interval_seconds", 60))
            schedule.every(iv).seconds.do(_dispatch, f"att:{did}", _device_flow, did, "attendance")
            _dispatch(f"att:{did}", _device_flow, did, "attendance")  # run once now
        if flows.get("provisioning"):
            iv = int(scfg.get("provisioning", {}).get("interval_seconds", 3600))
            schedule.every(iv).seconds.do(_dispatch, f"prov:{did}", _device_flow, did, "provisioning")
        if flows.get("templates"):
            iv = int(scfg.get("templates", {}).get("interval_seconds", 3600))
            schedule.every(iv).seconds.do(_dispatch, f"tmpl:{did}", _device_flow, did, "templates")

    # command queue drain
    poll = int(scfg.get("commands", {}).get("poll_seconds", 15))
    schedule.every(poll).seconds.do(_dispatch, "commands", _commands_job)

    # corrections (opt-in)
    if scfg.get("corrections", {}).get("enabled"):
        iv = int(scfg.get("corrections", {}).get("interval_seconds", 3600))
        schedule.every(iv).seconds.do(_dispatch, "corrections", _corrections_job)

    if cfg.get("web", {}).get("enabled", True):
        _start_web(cfg)

    log.info("Orchestrator running — %d device(s). Ctrl+C to stop.", len(cfg_mgr.enabled_devices(cfg)))
    while not _shutdown.is_set():
        schedule.run_pending()
        _shutdown.wait(timeout=1)

    _pool.shutdown(wait=False)
    log.info("Orchestrator stopped")


def _start_web(cfg: dict) -> None:
    from connector.web import create_app
    web_cfg = cfg.get("web", {})
    app = create_app(cfg)
    t = threading.Thread(
        target=lambda: app.run(host=web_cfg.get("host", "0.0.0.0"),
                               port=int(web_cfg.get("port", 5000)),
                               debug=False, use_reloader=False),
        daemon=True, name="web-ui",
    )
    t.start()
    log.info("Web UI on http://%s:%s", web_cfg.get("host", "0.0.0.0"), web_cfg.get("port", 5000))
