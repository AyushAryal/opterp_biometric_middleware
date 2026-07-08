"""
connector/device_dump.py — capture real device data to JSON for offline replay.

A dump feeds the MockDriver (DEV_MODE), so you can develop against real captured data
without the hardware. Capture goes through the driver seam, so it works for any driver
that supports users + attendance reads, not just ZK.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

DUMP_DIR = Path(__file__).resolve().parent.parent / "device_dumps"
DUMP_DIR.mkdir(parents=True, exist_ok=True)
LATEST_DUMP = DUMP_DIR / "latest_dump.json"


def capture_device_data(device_cfg: dict, filename: str | None = None) -> dict:
    """Connect to the real device described by ``device_cfg`` and snapshot it."""
    from connector.drivers.zkteco import ZKTecoDriver  # real device, bypass DEV_MODE mock

    drv = ZKTecoDriver(
        device_id=device_cfg.get("id", "device-1"),
        connection=device_cfg.get("connection", {}),
        timezone=device_cfg.get("timezone", "UTC"),
    )
    log.info("Capturing device data from %s...", drv.device_id)
    users = [u.to_dict() for u in drv.list_users()]
    events = drv.fetch_attendance()

    dump = {
        "metadata": {
            "device_id": drv.device_id,
            "device_ip": device_cfg.get("connection", {}).get("ip"),
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "user_count": len(users),
            "entry_count": len(events),
        },
        "users": users,
        "entries": [
            {"device_uid": e.device_uid, "punch_time": e.timestamp.isoformat(),
             "punch_type": e.direction.value, "raw_status": e.raw_status}
            for e in events
        ],
    }

    name = filename or f"dump_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    (DUMP_DIR / f"{name}.json").write_text(json.dumps(dump, indent=2))
    LATEST_DUMP.write_text(json.dumps(dump, indent=2))
    log.info("Captured %d users, %d entries → %s.json", len(users), len(events), name)
    return dump


def load_device_dump(filename: str | None = None) -> dict | None:
    path = LATEST_DUMP if filename is None else DUMP_DIR / f"{filename}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except Exception as exc:
        log.error("Failed to load dump %s: %s", path, exc)
        return None


def list_device_dumps() -> list[dict]:
    dumps = []
    for f in sorted(DUMP_DIR.glob("dump_*.json"), reverse=True):
        try:
            data = json.loads(f.read_text())
            dumps.append({"filename": f.stem, "path": str(f), **data.get("metadata", {})})
        except Exception as exc:
            log.warning("Failed to read dump %s: %s", f, exc)
    return dumps
