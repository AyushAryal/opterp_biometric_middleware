"""
connector/drivers/mock.py — offline driver for development (DEV_MODE) and demos.

Serves data from a captured device dump if one exists (see connector/device_dump.py),
otherwise generates realistic fake data. It advertises the *full* capability set and
keeps an in-memory model of users/templates so the reverse flows (provisioning,
templates, commands) actually do something observable without hardware.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone

from connector.drivers.base import BiometricDriver
from connector.models import (
    BioTemplate,
    Capabilities,
    CommandResult,
    CommandType,
    ConnResult,
    DeviceCommand,
    DeviceInfo,
    DeviceUser,
    Direction,
    Feature,
    PunchEvent,
)

log = logging.getLogger(__name__)

_MOCK_USERS = [
    {"uid": "1", "name": "John Doe", "privilege": 0, "group_id": "1"},
    {"uid": "2", "name": "Jane Smith", "privilege": 0, "group_id": "1"},
    {"uid": "3", "name": "Alice Johnson", "privilege": 0, "group_id": "2"},
    {"uid": "4", "name": "Bob Wilson", "privilege": 0, "group_id": "2"},
    {"uid": "5", "name": "Charlie Brown", "privilege": 14, "group_id": "1"},
]


class MockDriver(BiometricDriver):
    driver_name = "mock"
    display_name = "Mock / Dump Replay"

    # in-memory device state, keyed per device_id so multiple mock devices are independent
    _state: dict[str, dict] = {}

    def _dev(self) -> dict:
        return self._state.setdefault(self.device_id, {"users": None, "templates": {}})

    def _dump(self) -> dict | None:
        try:
            from connector.device_dump import load_device_dump
            return load_device_dump()
        except Exception:
            return None

    def capabilities(self) -> Capabilities:
        return Capabilities.of(
            features=[
                Feature.ATTENDANCE_READ, Feature.ATTENDANCE_CLEAR,
                Feature.USERS_READ, Feature.USERS_WRITE,
                Feature.TEMPLATES_READ, Feature.TEMPLATES_WRITE,
            ],
            commands=[c for c in CommandType],
        )

    def test_connection(self) -> ConnResult:
        return ConnResult(ok=True, device_id=self.device_id, info=self.device_info(), latency_ms=1.0)

    def device_info(self) -> DeviceInfo:
        dump = self._dump()
        meta = (dump or {}).get("metadata", {})
        users = self._users_raw()
        return DeviceInfo(
            device_id=self.device_id,
            serial=f"MOCK-{self.device_id}",
            firmware=str(meta.get("firmware", "dev")),
            platform="mock",
            user_count=len(users),
            attendance_count=meta.get("entry_count", 0),
        )

    # ── attendance ──────────────────────────────────────────────
    def fetch_attendance(self, since=None) -> list[PunchEvent]:
        dump = self._dump()
        events: list[PunchEvent] = []
        if dump and dump.get("entries"):
            for e in dump["entries"]:
                ts = e["punch_time"]
                if isinstance(ts, str):
                    ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                events.append(PunchEvent(
                    device_id=self.device_id, device_uid=str(e["device_uid"]),
                    timestamp=ts,
                    direction=Direction(e.get("punch_type", "UNKNOWN")) if e.get("punch_type") in ("IN", "OUT") else Direction.UNKNOWN,
                    raw_status=e.get("raw_status"),
                ))
            log.info("%s: replayed %d punches from dump", self.device_id, len(events))
        else:
            events = self._generate(50)
            log.info("%s: generated %d mock punches", self.device_id, len(events))
        if since is not None:
            events = [e for e in events if e.timestamp >= since]
        return events

    def _generate(self, count: int) -> list[PunchEvent]:
        now = datetime.now(timezone.utc)
        out: list[PunchEvent] = []
        for u in _MOCK_USERS:
            for day in (2, 1, 0):
                base = (now - timedelta(days=day)).replace(hour=8, minute=0, second=0, microsecond=0)
                t_in = base + timedelta(minutes=(hash((u["uid"], day)) % 60) - 30)
                out.append(PunchEvent(self.device_id, u["uid"], t_in, Direction.IN, 0))
                t_out = t_in + timedelta(hours=8, minutes=(hash((u["uid"], day, "o")) % 90) - 30)
                out.append(PunchEvent(self.device_id, u["uid"], t_out, Direction.OUT, 1))
        out.sort(key=lambda e: e.timestamp, reverse=True)
        return out[:count]

    def clear_attendance(self) -> None:
        log.warning("%s (mock): clear_attendance no-op", self.device_id)

    # ── users ───────────────────────────────────────────────────
    def _users_raw(self) -> list[dict]:
        d = self._dev()
        if d["users"] is not None:
            return d["users"]
        dump = self._dump()
        base = (dump or {}).get("users") if dump else None
        d["users"] = list(base) if base else [dict(u) for u in _MOCK_USERS]
        return d["users"]

    def list_users(self) -> list[DeviceUser]:
        return [
            DeviceUser(
                uid=str(u.get("uid") or u.get("user_id")),
                name=u.get("name", ""),
                privilege=int(u.get("privilege", 0) or 0),
                group_id=str(u.get("group_id") or "") or None,
                template_count=len(self._dev()["templates"].get(str(u.get("uid")), [])),
            )
            for u in self._users_raw()
        ]

    def upsert_user(self, user: DeviceUser) -> None:
        users = self._users_raw()
        for u in users:
            if str(u.get("uid")) == str(user.uid):
                u.update({"name": user.name, "privilege": user.privilege, "group_id": user.group_id})
                log.info("%s (mock): updated user %s", self.device_id, user.uid)
                return
        users.append({"uid": user.uid, "name": user.name, "privilege": user.privilege, "group_id": user.group_id})
        log.info("%s (mock): created user %s (%s)", self.device_id, user.uid, user.name)

    def delete_user(self, uid: str) -> None:
        d = self._dev()
        d["users"] = [u for u in self._users_raw() if str(u.get("uid")) != str(uid)]
        log.info("%s (mock): deleted user %s", self.device_id, uid)

    # ── templates ───────────────────────────────────────────────
    def get_templates(self, uid: str) -> list[BioTemplate]:
        return list(self._dev()["templates"].get(str(uid), []))

    def set_templates(self, uid: str, templates: list[BioTemplate]) -> None:
        self._dev()["templates"][str(uid)] = list(templates)
        log.info("%s (mock): stored %d templates for %s", self.device_id, len(templates), uid)

    # ── commands ────────────────────────────────────────────────
    def execute(self, cmd: DeviceCommand) -> CommandResult:
        log.info("%s (mock): executed command %s payload=%s", self.device_id, cmd.type, cmd.payload)
        if cmd.type == CommandType.LIVE_CAPTURE:
            return CommandResult(ok=True, output=[{"uid": "1", "status": 0}])
        return CommandResult(ok=True, output="ok (mock)")
