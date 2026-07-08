"""
connector/engine/corrections.py — HRMS → device correction reconciliation (↓, opt-in).

The HRMS is the system of record for attendance. When a checkin is edited/deleted there,
this flow surfaces the change so the local buffer (and, where meaningful, device state)
can be reconciled. Off by default — enable via sync.corrections.enabled.

REST APIs can't reliably report *deletes*, so this currently reports edits and logs them;
extend when a webhook / change-feed is available on the HRMS side.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from connector import database as db

log = logging.getLogger("connector.sync.corrections")


def run(connector, cfg: dict) -> dict:
    ccfg = cfg.get("sync", {}).get("corrections", {})
    since = datetime.now(timezone.utc) - timedelta(seconds=int(ccfg.get("interval_seconds", 3600)) * 2)
    summary = {"job_type": "corrections", "device_id": None,
               "started_at": datetime.now(timezone.utc).isoformat(),
               "records_fetched": 0, "records_pushed": 0, "records_failed": 0, "status": "running"}
    try:
        changes = connector.list_checkin_changes(since)
        summary["records_fetched"] = len(changes)
        for ch in changes:
            log.info("HRMS correction: %s %s @ %s (%s)", ch.op, ch.employee_ext_id, ch.timestamp, ch.ref)
        summary["status"] = "success"
    except Exception as exc:
        summary.update(status="error", error=str(exc))
    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    db.save_run(summary)
    return summary
