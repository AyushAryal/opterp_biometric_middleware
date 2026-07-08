"""
connector/engine/commands.py — durable control-plane queue drain (↓).

Commands (restart, set_time, clear, open_door, live_capture, …) are enqueued by the UI/
CLI into `command_queue` and drained here. Same durability pattern as attendance: a
failed command is recorded and can be retried; nothing is lost on a crash.
"""
from __future__ import annotations

import json
import logging

from connector import database as db
from connector.drivers import build_driver
from connector.models import CommandType, DeviceCommand

log = logging.getLogger("connector.sync.commands")


def enqueue(device_id: str, ctype: str, payload: dict | None = None, created_by="ui") -> int:
    with db.get_connection() as conn:
        return db.enqueue_command(conn, device_id, ctype, payload, created_by)


def drain(cfg: dict, limit: int = 20) -> int:
    """Execute due commands. Returns how many were processed."""
    from config import manager as cfg_mgr

    with db.get_connection() as conn:
        due = db.fetch_due_commands(conn, limit)
    if not due:
        return 0

    processed = 0
    drivers: dict[str, object] = {}
    for cmd in due:
        device_cfg = cfg_mgr.get_device(cfg, cmd["device_id"])
        if not device_cfg:
            _finish(cmd["id"], "error", {"error": f"unknown device {cmd['device_id']}"})
            continue
        try:
            drv = drivers.get(cmd["device_id"]) or build_driver(device_cfg)
            drivers[cmd["device_id"]] = drv
            payload = json.loads(cmd["payload"] or "{}")
            result = drv.execute(DeviceCommand(type=cmd["type"], device_id=cmd["device_id"], payload=payload))
            _finish(cmd["id"], "done" if result.ok else "error",
                    {"output": result.output, "error": result.error})
            processed += 1
        except Exception as exc:
            log.error("command %s (%s) failed: %s", cmd["id"], cmd["type"], exc)
            _finish(cmd["id"], "error", {"error": str(exc)})
    return processed


def _finish(cmd_id: int, status: str, result: dict) -> None:
    with db.get_connection() as conn:
        db.mark_command(conn, cmd_id, status, result)
