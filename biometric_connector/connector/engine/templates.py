"""
connector/engine/templates.py — biometric template sync (↕), enroll-once model.

    capture()     device → central store   (read a device's templates, key by employee)
    distribute()  central store → device   (push a person's templates to a device)

So a fingerprint enrolled on one device can be pushed to every other device the person
is assigned to, without re-enrolling. Cross-vendor portability is out of scope — the
central store keys templates by ``algo_version`` and only compatible devices consume them.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any

from connector import database as db
from connector import mapping
from connector.models import BioTemplate, Feature

log = logging.getLogger("connector.sync.templates")


def capture(driver, connector=None) -> dict:
    device_id = driver.device_id
    result = {"job_type": "templates", "device_id": device_id, "records_pushed": 0, "records_failed": 0,
              "started_at": datetime.now(timezone.utc).isoformat(), "status": "running"}
    if not driver.capabilities().has(Feature.TEMPLATES_READ):
        result.update(status="error", error="device cannot read templates")
        db.save_run(result)
        return result

    with db.get_connection() as conn:
        for u in driver.list_users():
            ext = mapping.resolve(conn, device_id, u.uid, connector)
            if not ext:
                continue
            try:
                for t in driver.get_templates(u.uid):
                    if not t.data:
                        continue
                    thash = hashlib.sha1(t.data.encode()).hexdigest()[:16]
                    db.upsert_template(conn, ext, t.kind, t.finger_index, t.data, t.algo_version, thash)
                    result["records_pushed"] += 1
                conn.commit()
            except Exception as exc:
                log.warning("%s: capture templates uid=%s failed: %s", device_id, u.uid, exc)
                result["records_failed"] += 1
    result.update(status="success" if result["records_failed"] == 0 else "partial",
                  finished_at=datetime.now(timezone.utc).isoformat())
    db.save_run(result)
    return result


def distribute(driver, connector=None) -> dict:
    device_id = driver.device_id
    result: dict[str, Any] = {"job_type": "templates", "device_id": device_id, "records_pushed": 0,
                              "records_failed": 0, "started_at": datetime.now(timezone.utc).isoformat(),
                              "status": "running"}
    if not driver.capabilities().has(Feature.TEMPLATES_WRITE):
        result.update(status="error", error="device cannot write templates")
        db.save_run(result)
        return result

    with db.get_connection() as conn:
        for u in driver.list_users():
            ext = mapping.resolve(conn, device_id, u.uid, connector)
            if not ext:
                continue
            rows = db.get_templates_for(conn, ext)
            if not rows:
                continue
            tmpls = [BioTemplate(uid=u.uid, kind=r["kind"], finger_index=r["finger_index"],
                                 data=r["data"], algo_version=r["algo_version"] or "") for r in rows]
            try:
                driver.set_templates(u.uid, tmpls)
                result["records_pushed"] += len(tmpls)
            except Exception as exc:
                log.warning("%s: distribute templates uid=%s failed: %s", device_id, u.uid, exc)
                result["records_failed"] += 1
    result.update(status="success" if result["records_failed"] == 0 else "partial",
                  finished_at=datetime.now(timezone.utc).isoformat())
    db.save_run(result)
    return result


def run(driver, connector, cfg: dict) -> dict:
    """Scheduled template pass: capture from the device, then distribute the union back."""
    cap = capture(driver, connector)
    dist = distribute(driver, connector)
    return {"job_type": "templates", "device_id": driver.device_id,
            "records_pushed": cap["records_pushed"] + dist["records_pushed"],
            "records_failed": cap["records_failed"] + dist["records_failed"],
            "status": "success" if cap["status"] != "error" and dist["status"] != "error" else "error"}
