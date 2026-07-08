"""
connector/mapping.py — the single source of truth for device-uid → employee resolution.

Replaces the three schemes that used to disagree (Employee.attendance_device_id, the
never-read device_mappings.json, and the broken write-back). Resolution order:

    1. local `mappings` table   (fast, offline, authoritative once set)
    2. HRMS connector lookup     (attendance_device_id on the employee) — cached back
       into the local table as source='hrms'
    3. unresolved                (surfaced in the UI as an "unmapped" device uid)

Both sync directions read and write through here, so there is exactly one story.
"""
from __future__ import annotations

import logging

from connector import database as db

log = logging.getLogger(__name__)


def resolve(conn, device_id: str, device_uid: str, connector=None) -> str | None:
    """Return the employee ext_id for a device uid, consulting local then HRMS."""
    ext = db.get_mapping(conn, device_id, device_uid)
    if ext:
        return ext
    if connector is not None:
        try:
            ext = connector.resolve_employee(device_id, device_uid)
        except Exception as exc:
            log.warning("HRMS resolve failed for %s/%s: %s", device_id, device_uid, exc)
            ext = None
        if ext:
            db.set_mapping(conn, device_id, device_uid, ext, source="hrms")
            log.debug("Cached mapping %s/%s → %s (hrms)", device_id, device_uid, ext)
            return ext
    return None


# ── manual CRUD (used by the UI / CLI) ──────────────────────────
def set_manual(conn, device_id: str, device_uid: str, ext_id: str) -> None:
    db.set_mapping(conn, device_id, device_uid, ext_id, source="manual")


def remove(conn, device_id: str, device_uid: str) -> bool:
    return db.delete_mapping(conn, device_id, device_uid)


def all_mappings(conn) -> list[dict]:
    return db.list_mappings(conn)


def unmapped(conn, device_id: str | None = None) -> list[dict]:
    return db.unmapped_uids(conn, device_id)


# ── bulk sync from HRMS ─────────────────────────────────────────
def sync_from_hrms(conn, connector) -> dict:
    """Pull every employee's device id from the HRMS into the local mapping table."""
    result = {"pulled": 0, "skipped": 0}
    for emp in connector.list_employees():
        if emp.device_uids:
            for uid in emp.device_uids:
                if uid:
                    db.set_mapping(conn, "*", str(uid), emp.ext_id, source="hrms")
                    result["pulled"] += 1
        else:
            result["skipped"] += 1
    log.info("Mapping sync from HRMS: %(pulled)d pulled, %(skipped)d without device id", result)
    return result


# ── CSV import/export ───────────────────────────────────────────
def export_csv(conn) -> str:
    lines = ["device_id,device_uid,employee_ext_id,source"]
    for m in db.list_mappings(conn):
        lines.append(f"{m['device_id']},{m['device_uid']},{m['employee_ext_id']},{m['source']}")
    return "\n".join(lines)


def import_csv(conn, content: str) -> dict:
    result = {"imported": 0, "errors": 0, "errors_list": []}
    for i, line in enumerate(content.strip().splitlines(), 1):
        if i == 1 and line.lower().startswith("device_id"):
            continue
        parts = [p.strip() for p in line.split(",")]
        # accept 2-col (device_uid,employee) or 3+col (device_id,device_uid,employee)
        try:
            if len(parts) == 2:
                device_id, device_uid, ext = "*", parts[0], parts[1]
            elif len(parts) >= 3:
                device_id, device_uid, ext = parts[0], parts[1], parts[2]
            else:
                raise ValueError("expected 2 or 3 columns")
            db.set_mapping(conn, device_id or "*", device_uid, ext, source="manual")
            result["imported"] += 1
        except Exception as exc:
            result["errors"] += 1
            result["errors_list"].append(f"line {i}: {exc}")
    return result
