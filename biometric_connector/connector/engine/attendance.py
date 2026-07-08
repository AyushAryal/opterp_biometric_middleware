"""
connector/engine/attendance.py — device → HRMS punch flow (the original pipeline,
generalized to any driver + connector).

    fetch punches → buffer+dedup in SQLite → resolve employee → push → mark/retry

The SQLite buffer + retry queue + dead-lettering are preserved exactly; only the
device and HRMS ends are now abstract.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from connector import database as db
from connector import mapping
from connector.models import CanonicalCheckin, Direction

log = logging.getLogger("connector.sync")

DEAD_LETTER_THRESHOLD = 5


def _backoff(attempts: int) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=min(2.0 ** attempts, 240))


def run(driver, connector, cfg: dict) -> dict:
    device_id = driver.device_id
    scfg = cfg.get("sync", {}).get("attendance", {})
    started = datetime.now(timezone.utc)
    summary: dict[str, Any] = {
        "job_type": "attendance", "device_id": device_id,
        "started_at": started.isoformat(), "records_fetched": 0, "records_new": 0,
        "records_pushed": 0, "records_failed": 0, "status": "running", "error": None,
    }

    # 1. fetch from device
    try:
        events = driver.fetch_attendance()
    except Exception as exc:
        log.error("%s: device fetch failed: %s", device_id, exc)
        summary.update(status="error", error=str(exc), finished_at=datetime.now(timezone.utc).isoformat())
        db.save_run(summary)
        _touch(device_id, status="error", last_error=str(exc))
        return summary

    summary["records_fetched"] = len(events)

    # 2. buffer + dedup + enqueue
    with db.get_connection() as conn:
        new = 0
        for ev in events:
            aid = db.insert_punch(
                conn, device_id=ev.device_id, device_uid=ev.device_uid,
                punch_time=ev.timestamp, direction=ev.direction, raw_status=ev.raw_status,
            )
            if aid is not None:
                db.enqueue(conn, aid)
                new += 1
    summary["records_new"] = new

    # 3+4. push pending (short write-txns so concurrent device threads don't deadlock)
    with db.get_connection() as conn:
        pending = db.fetch_pending(conn, batch=int(scfg.get("batch_size", 200)), device_id=device_id)
        for row in pending:
            if row["sync_attempts"] >= DEAD_LETTER_THRESHOLD:
                continue

            ext = row["employee_ext_id"] or mapping.resolve(conn, device_id, row["device_uid"], connector)
            conn.commit()  # release any write from resolve() caching before network I/O
            if not ext:
                db.mark_failed(conn, row["id"], f"unmapped device_uid={row['device_uid']}",
                               _backoff(row["sync_attempts"]))
                conn.commit()
                summary["records_failed"] += 1
                continue
            if not row["employee_ext_id"]:
                db.set_employee(conn, row["id"], ext)

            checkin = CanonicalCheckin(
                employee_ext_id=ext,
                timestamp=db.parse_dt(row["punch_time"]),
                direction=Direction(row["direction"]) if row["direction"] in ("IN", "OUT") else Direction.UNKNOWN,
                device_id=device_id, device_uid=row["device_uid"],
            )
            try:
                res = connector.push_checkin(checkin)
                if res.ok:
                    db.mark_synced(conn, row["id"], res.ref or ("DUPLICATE" if res.duplicate else None))
                    summary["records_pushed"] += 1
                else:
                    db.mark_failed(conn, row["id"], res.error or "push failed", _backoff(row["sync_attempts"]))
                    summary["records_failed"] += 1
            except Exception as exc:
                db.mark_failed(conn, row["id"], str(exc), _backoff(row["sync_attempts"]))
                summary["records_failed"] += 1
            conn.commit()

    # optional: clear device log once everything is confirmed synced
    if scfg.get("clear_device_after_sync") and summary["records_failed"] == 0 and summary["records_new"] > 0:
        try:
            driver.clear_attendance()
        except Exception as exc:
            log.warning("%s: clear_attendance failed: %s", device_id, exc)

    summary["status"] = (
        "success" if summary["records_failed"] == 0 else
        "partial" if summary["records_pushed"] > 0 else "error"
    )
    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    db.save_run(summary)
    _touch(device_id, status="online",
           last_seen_at=datetime.now(timezone.utc).isoformat(),
           last_attendance_at=datetime.now(timezone.utc).isoformat(), last_error=None)
    log.info("%s attendance — fetched=%d new=%d pushed=%d failed=%d status=%s", device_id,
             summary["records_fetched"], summary["records_new"], summary["records_pushed"],
             summary["records_failed"], summary["status"])
    return summary


def _touch(device_id: str, **fields) -> None:
    try:
        with db.get_connection() as conn:
            db.touch_device(conn, device_id, **fields)
    except Exception as exc:
        log.debug("touch_device failed: %s", exc)
