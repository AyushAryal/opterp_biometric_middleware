"""
connector/sync.py — Core sync engine.

Flow
----
1.  Open device, fetch all attendance records.
2.  Deduplicate against the local DB (UNIQUE constraint).
3.  For each new record: look up employee ID in ERPNext.
4.  POST to ERPNext Employee Checkin.
5.  Mark synced / enqueue for retry.
6.  Record the sync run in sync_runs table.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from connector import database as db
from connector.device import fetch_attendance
from connector.frappe_client import FrappeClient, FrappeError

log = logging.getLogger("connector.sync")

MAX_RETRY_ATTEMPTS = 10
DEAD_LETTER_THRESHOLD = 5


def _next_backoff(attempts: int, base: float = 2.0) -> datetime:
    """Exponential back-off: 2^attempts minutes, capped at 4 hours."""
    delay = min(base ** attempts, 240)
    return datetime.now(timezone.utc) + timedelta(minutes=delay)


def run_sync(cfg: dict) -> dict:
    """
    Execute one full sync cycle.

    Returns a summary dict with counts and status.
    """
    device_cfg = cfg["device"]
    frappe_cfg = cfg["frappe"]
    sync_cfg   = cfg["sync"]

    started_at = datetime.now(timezone.utc)
    summary: dict[str, Any] = {
        "started_at":      started_at.isoformat(),
        "records_fetched": 0,
        "records_new":     0,
        "records_pushed":  0,
        "records_failed":  0,
        "status":          "running",
        "error":           None,
    }

    # ------------------------------------------------------------------ 1. fetch
    try:
        raw_records = fetch_attendance(
            ip          = device_cfg["ip"],
            port        = int(device_cfg["port"]),
            timeout     = int(device_cfg["timeout"]),
            retries     = int(device_cfg.get("retries", 3)),
            retry_delay = int(device_cfg.get("retry_delay", 5)),
        )
    except Exception as exc:
        log.error("Device fetch failed: %s", exc)
        summary["status"] = "error"
        summary["error"]  = str(exc)
        _save_run(summary, started_at)
        return summary

    summary["records_fetched"] = len(raw_records)
    log.info("Fetched %d records from device", len(raw_records))

    # ------------------------------------------------------------------ 2. store
    client = FrappeClient(
        url         = frappe_cfg["url"],
        api_key     = frappe_cfg["api_key"],
        api_secret  = frappe_cfg["api_secret"],
        timeout     = int(frappe_cfg.get("timeout", 30)),
        max_retries = int(frappe_cfg.get("max_retries", 5)),
        backoff_factor = float(frappe_cfg.get("backoff_factor", 2.0)),
    )

    with db.get_connection() as conn:
        new_ids: list[int] = []
        for rec in raw_records:
            aid = db.insert_attendance(
                conn,
                device_uid  = rec["device_uid"],
                punch_time  = rec["punch_time"],
                punch_type  = rec["punch_type"],
                raw_status  = rec["raw_status"],
                device_ip   = device_cfg["ip"],
            )
            if aid is not None:
                db.enqueue(conn, aid)
                new_ids.append(aid)

    summary["records_new"] = len(new_ids)
    log.info("%d new records stored", len(new_ids))

    # ------------------------------------------------------------------ 3+4. push pending
    with db.get_connection() as conn:
        pending = db.fetch_pending(conn, batch=int(sync_cfg.get("batch_size", 200)))
        log.info("Pushing %d pending records to ERPNext", len(pending))

        for row in pending:
            # Skip dead-letter items
            if row["sync_attempts"] >= DEAD_LETTER_THRESHOLD:
                log.warning(
                    "Skipping dead-letter record id=%d uid=%s time=%s",
                    row["id"], row["device_uid"], row["punch_time"],
                )
                continue

            # Employee lookup
            employee = row["employee_id"] or client.get_employee_id(row["device_uid"])
            if not employee:
                log.warning(
                    "No employee mapping for device_uid=%s — skipping", row["device_uid"]
                )
                db.mark_failed(
                    conn, row["id"],
                    f"No employee mapping for device_uid={row['device_uid']}",
                    _next_backoff(row["sync_attempts"]),
                )
                summary["records_failed"] += 1
                continue

            # POST to ERPNext
            try:
                frappe_name = client.post_checkin(
                    employee  = employee,
                    log_type  = row["punch_type"],
                    time      = row["punch_time"],
                    device_id = device_cfg["ip"],
                )
                db.mark_synced(conn, row["id"], frappe_name)
                summary["records_pushed"] += 1
                log.debug(
                    "Pushed id=%d → %s (employee=%s)", row["id"], frappe_name, employee
                )
            except FrappeError as exc:
                log.error("Frappe error for id=%d: %s", row["id"], exc)
                db.mark_failed(
                    conn, row["id"], str(exc), _next_backoff(row["sync_attempts"])
                )
                summary["records_failed"] += 1

    summary["status"] = (
        "success"  if summary["records_failed"] == 0 else
        "partial"  if summary["records_pushed"]  > 0 else
        "error"
    )
    _save_run(summary, started_at)
    log.info(
        "Sync complete — fetched=%d new=%d pushed=%d failed=%d status=%s",
        summary["records_fetched"], summary["records_new"],
        summary["records_pushed"], summary["records_failed"],
        summary["status"],
    )
    return summary


def _save_run(summary: dict, started_at: datetime) -> None:
    finished_at = datetime.now(timezone.utc).isoformat()
    try:
        with db.get_connection() as conn:
            conn.execute(
                """
                INSERT INTO sync_runs
                    (started_at, finished_at, records_fetched, records_new,
                     records_pushed, records_failed, error, status)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    started_at.isoformat(),
                    finished_at,
                    summary.get("records_fetched", 0),
                    summary.get("records_new",     0),
                    summary.get("records_pushed",  0),
                    summary.get("records_failed",  0),
                    summary.get("error"),
                    summary.get("status", "error"),
                ),
            )
    except Exception as exc:
        log.error("Failed to save sync run: %s", exc)
