"""
connector/engine/provisioning.py — HRMS → device user provisioning (reverse flow).

Pulls active employees from the HRMS and makes the device's user list match. A diff
against `enrolled_users` means only *changes* are pushed each run.

Assignment model (kept simple for the "few devices per site" target): every active
employee that has a device id (``attendance_device_id`` / ``code``) is provisioned to
every provisioning-enabled device. Extend `_assigned()` for per-device assignment.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any

from connector import database as db
from connector.models import DeviceUser, Feature

log = logging.getLogger("connector.sync.provision")


def _name_hash(name: str, privilege: int) -> str:
    return hashlib.sha1(f"{name}|{privilege}".encode()).hexdigest()[:16]


def _assigned(employees, device_id: str) -> dict[str, DeviceUser]:
    desired: dict[str, DeviceUser] = {}
    for e in employees:
        if not e.active:
            continue
        uid = (e.code or (e.device_uids[0] if e.device_uids else "")).strip()
        if not uid:
            continue
        desired[uid] = DeviceUser(uid=uid, name=e.name or e.ext_id, privilege=0)
    return desired


def run(driver, connector, cfg: dict) -> dict:
    device_id = driver.device_id
    pcfg = cfg.get("sync", {}).get("provisioning", {})
    started = datetime.now(timezone.utc)
    summary: dict[str, Any] = {
        "job_type": "provisioning", "device_id": device_id, "started_at": started.isoformat(),
        "records_fetched": 0, "records_new": 0, "records_pushed": 0, "records_failed": 0,
        "status": "running", "error": None,
    }

    if not driver.capabilities().has(Feature.USERS_WRITE):
        summary.update(status="error", error="device does not support user provisioning")
        db.save_run(summary)
        return summary

    try:
        employees = connector.list_employees()
    except Exception as exc:
        summary.update(status="error", error=str(exc), finished_at=datetime.now(timezone.utc).isoformat())
        db.save_run(summary)
        return summary

    summary["records_fetched"] = len(employees)
    desired = _assigned(employees, device_id)
    by_uid = {(e.code or (e.device_uids[0] if e.device_uids else "")): e for e in employees}

    with db.get_connection() as conn:
        enrolled = db.list_enrolled(conn, device_id)

        # upsert new/changed
        for uid, du in desired.items():
            nh = _name_hash(du.name, du.privilege)
            prev = enrolled.get(uid)
            if prev and prev.get("name_hash") == nh:
                continue
            try:
                driver.upsert_user(du)
                ext = by_uid.get(uid).ext_id if by_uid.get(uid) else None
                db.upsert_enrolled(conn, device_id, uid, ext, nh, prev.get("template_hash") if prev else None)
                if ext:
                    db.set_mapping(conn, device_id, uid, ext, source="auto")
                    if pcfg.get("write_back_device_id") and by_uid[uid] and not by_uid[uid].code:
                        try:
                            connector.set_device_uid(ext, uid)
                        except Exception:
                            pass
                summary["records_pushed"] += 1
                conn.commit()
            except Exception as exc:
                log.error("%s: provision uid=%s failed: %s", device_id, uid, exc)
                summary["records_failed"] += 1

        # remove stale users (opt-in)
        if pcfg.get("delete_stale"):
            for uid in list(enrolled):
                if uid not in desired:
                    try:
                        driver.delete_user(uid)
                        db.delete_enrolled(conn, device_id, uid)
                        conn.commit()
                    except Exception as exc:
                        log.warning("%s: delete stale uid=%s failed: %s", device_id, uid, exc)
                        summary["records_failed"] += 1

    summary["status"] = "success" if summary["records_failed"] == 0 else "partial"
    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    db.save_run(summary)
    try:
        with db.get_connection() as conn:
            db.touch_device(conn, device_id, last_provision_at=datetime.now(timezone.utc).isoformat())
    except Exception:
        pass
    log.info("%s provisioning — employees=%d pushed=%d failed=%d",
             device_id, len(employees), summary["records_pushed"], summary["records_failed"])
    return summary
