"""
connector/drivers/zkteco.py — reference driver for ZK/ZKTeco devices (pyzk).

This is the *reference* implementation of the driver seam: it exercises every method
the interface exposes (attendance, users, templates, commands), which validates that
the abstraction is real and not just aspirational. It absorbs the logic that used to
live in the old flat ``connector/device.py``.

pyzk forks vary in which methods exist, so device introspection is defensive.
"""
from __future__ import annotations

import base64
import logging
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Generator
from connector.drivers.base import BiometricDriver
from connector.tzutil import get_tz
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
    DriverError,
    Feature,
    NotSupported,
    PunchEvent,
)

log = logging.getLogger(__name__)

try:
    from zk import ZK
    ZK_AVAILABLE = True
except ImportError:  # pragma: no cover
    ZK_AVAILABLE = False
    log.warning("pyzk not installed — ZKTeco driver will be unavailable")

# ZK "punch" code → canonical direction (this is the real in/out field; the record's
# "status" byte is a verify/state flag and is usually constant, so must NOT be used).
#   0 Check-In · 1 Check-Out · 2 Break-Out · 3 Break-In · 4 Overtime-In · 5 Overtime-Out
_PUNCH_MAP: dict[int, Direction] = {
    0: Direction.IN,
    1: Direction.OUT,
    2: Direction.OUT,
    3: Direction.IN,
    4: Direction.IN,
    5: Direction.OUT,
}


class ZKTecoDriver(BiometricDriver):
    driver_name = "zkteco"
    display_name = "ZKTeco (pyzk)"

    def _tz(self):
        return get_tz(self.timezone)

    # ── connection ──────────────────────────────────────────────
    @contextmanager
    def _open(self, retries: int | None = None) -> Generator:
        if not ZK_AVAILABLE:
            raise DriverError("pyzk is not installed. Run: pip install pyzk")

        c = self.connection
        ip = c["ip"]
        port = int(c.get("port", 4370))
        timeout = int(c.get("timeout", 10))
        retries = int(c.get("retries", 3)) if retries is None else retries
        retry_delay = int(c.get("retry_delay", 5))
        password = int(c.get("password", 0) or 0)
        force_udp = bool(c.get("force_udp", False))

        conn = None
        last_exc: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                zk = ZK(
                    ip, port=port, timeout=timeout, password=password,
                    force_udp=force_udp, ommit_ping=False,
                )
                conn = zk.connect()
                log.info("Connected to %s (%s:%d) attempt %d", self.device_id, ip, port, attempt)
                break
            except Exception as exc:
                last_exc = exc
                log.warning("Connect %s:%d attempt %d/%d failed: %s", ip, port, attempt, retries, exc)
                if attempt < retries:
                    time.sleep(retry_delay)
        else:
            raise DriverError(f"Could not connect to {self.device_id} ({ip}:{port}) after {retries} attempts") from last_exc

        try:
            yield conn
        finally:
            try:
                conn.disconnect()
            except Exception as exc:
                log.warning("Disconnect %s error: %s", self.device_id, exc)

    @contextmanager
    def _writing(self, conn) -> Generator:
        """Disable the device around a write, per pyzk guidance, then re-enable."""
        try:
            conn.disable_device()
        except Exception:
            pass
        try:
            yield
        finally:
            try:
                conn.enable_device()
            except Exception:
                pass

    def _to_utc(self, dt: datetime) -> datetime:
        """Device timestamps are naive local time — interpret in the device timezone."""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=self._tz())
        return dt.astimezone(timezone.utc)

    # ── identity ────────────────────────────────────────────────
    def capabilities(self) -> Capabilities:
        return Capabilities.of(
            features=[
                Feature.ATTENDANCE_READ, Feature.ATTENDANCE_CLEAR,
                Feature.USERS_READ, Feature.USERS_WRITE,
                Feature.TEMPLATES_READ, Feature.TEMPLATES_WRITE,
            ],
            commands=[
                CommandType.RESTART, CommandType.SET_TIME, CommandType.CLEAR_ATTENDANCE,
                CommandType.OPEN_DOOR, CommandType.LIVE_CAPTURE,
                CommandType.ENABLE, CommandType.DISABLE, CommandType.SYNC_USERS,
            ],
        )

    def test_connection(self) -> ConnResult:
        t0 = time.time()
        try:
            with self._open(retries=1) as conn:
                info = self._read_info(conn)
            return ConnResult(
                ok=True, device_id=self.device_id, info=info,
                latency_ms=round((time.time() - t0) * 1000, 1),
            )
        except Exception as exc:
            return ConnResult(ok=False, device_id=self.device_id, error=str(exc))

    def _read_info(self, conn) -> DeviceInfo:
        def _try(*names):
            for n in names:
                fn = getattr(conn, n, None)
                if callable(fn):
                    try:
                        return fn()
                    except Exception:
                        continue
            return None

        users = _try("get_users") or []
        return DeviceInfo(
            device_id=self.device_id,
            serial=str(_try("get_serialnumber", "get_serial_number") or "unknown"),
            firmware=str(_try("get_firmware_version", "get_firmware") or "unknown"),
            platform=str(_try("get_platform") or ""),
            user_count=len(users),
        )

    def device_info(self) -> DeviceInfo:
        with self._open(retries=1) as conn:
            return self._read_info(conn)

    # ── attendance ──────────────────────────────────────────────
    def fetch_attendance(self, since: datetime | None = None) -> list[PunchEvent]:
        with self._open() as conn:
            raw = conn.get_attendance() or []

        seen: set[tuple] = set()
        events: list[PunchEvent] = []
        for r in raw:
            uid = str(r.user_id)
            ts = self._to_utc(r.timestamp)
            if since is not None and ts < since:
                continue
            key = (uid, ts)
            if key in seen:
                continue
            seen.add(key)
            code = getattr(r, "punch", None)
            if code is None:              # rare firmwares don't populate punch → fall back
                code = r.status
            events.append(PunchEvent(
                device_id=self.device_id,
                device_uid=uid,
                timestamp=ts,
                direction=_PUNCH_MAP.get(code, Direction.UNKNOWN),
                raw_status=r.status,
                raw={"punch": getattr(r, "punch", None), "status": r.status},
            ))
        log.info("%s: fetched %d unique punches", self.device_id, len(events))
        return events

    def clear_attendance(self) -> None:
        with self._open() as conn:
            conn.clear_attendance()
        log.warning("%s: attendance log cleared on device", self.device_id)

    # ── users / provisioning ────────────────────────────────────
    def list_users(self) -> list[DeviceUser]:
        with self._open() as conn:
            raw = conn.get_users() or []
        users = []
        for u in raw:
            users.append(DeviceUser(
                uid=str(getattr(u, "user_id", "") or u.uid),
                name=getattr(u, "name", "") or f"User {u.uid}",
                privilege=int(getattr(u, "privilege", 0) or 0),
                password=getattr(u, "password", "") or "",
                card=str(getattr(u, "card", "") or ""),
                group_id=str(getattr(u, "group_id", "") or "") or None,
            ))
        return users

    def upsert_user(self, user: DeviceUser) -> None:
        with self._open() as conn, self._writing(conn):
            # pyzk set_user: uid is an internal slot; user_id is the string id shown as device_uid
            conn.set_user(
                uid=int(user.uid) if user.uid.isdigit() else 0,
                name=user.name[:24],
                privilege=user.privilege,
                password=user.password or "",
                group_id=user.group_id or "",
                user_id=str(user.uid),
                card=int(user.card) if str(user.card).isdigit() else 0,
            )
        log.info("%s: upserted user uid=%s name=%s", self.device_id, user.uid, user.name)

    def delete_user(self, uid: str) -> None:
        with self._open() as conn, self._writing(conn):
            conn.delete_user(user_id=str(uid))
        log.info("%s: deleted user uid=%s", self.device_id, uid)

    # ── templates ───────────────────────────────────────────────
    def get_templates(self, uid: str) -> list[BioTemplate]:
        out: list[BioTemplate] = []
        with self._open() as conn:
            fingers = []
            try:
                all_t = conn.get_templates() or []
                fingers = [t for t in all_t if str(getattr(t, "uid", "")) == str(uid)]
            except Exception:
                # fall back to per-finger fetch
                for fid in range(10):
                    try:
                        t = conn.get_user_template(uid=int(uid) if str(uid).isdigit() else 0, temp_id=fid)
                        if t:
                            fingers.append(t)
                    except Exception:
                        continue
        for t in fingers:
            data = getattr(t, "template", b"") or b""
            out.append(BioTemplate(
                uid=str(uid),
                kind="fp",
                finger_index=int(getattr(t, "fid", 0) or 0),
                data=base64.b64encode(data).decode() if data else "",
                size=len(data),
            ))
        return out

    def set_templates(self, uid: str, templates: list[BioTemplate]) -> None:
        try:
            from zk.finger import Finger  # type: ignore
        except Exception as exc:
            raise NotSupported(f"template write unavailable in this pyzk build: {exc}")

        with self._open() as conn, self._writing(conn):
            users = {str(getattr(u, "user_id", u.uid)): u for u in (conn.get_users() or [])}
            u = users.get(str(uid))
            if u is None:
                raise DriverError(f"cannot set templates: user {uid} not on device")
            fingers = [
                Finger(uid=u.uid, fid=t.finger_index, valid=1, template=base64.b64decode(t.data))
                for t in templates if t.data
            ]
            conn.save_user_template(u, fingers)
        log.info("%s: wrote %d templates for uid=%s", self.device_id, len(templates), uid)

    # ── commands ────────────────────────────────────────────────
    def execute(self, cmd: DeviceCommand) -> CommandResult:
        t = cmd.type
        try:
            with self._open() as conn:
                if t == CommandType.RESTART:
                    conn.restart()
                elif t == CommandType.SET_TIME:
                    conn.set_time(datetime.now(self._tz()).replace(tzinfo=None))
                elif t == CommandType.CLEAR_ATTENDANCE:
                    conn.clear_attendance()
                elif t == CommandType.OPEN_DOOR:
                    conn.unlock(int(cmd.payload.get("seconds", 3)))
                elif t == CommandType.ENABLE:
                    conn.enable_device()
                elif t == CommandType.DISABLE:
                    conn.disable_device()
                elif t == CommandType.LIVE_CAPTURE:
                    captured = []
                    for att in conn.live_capture(int(cmd.payload.get("timeout", 10))):
                        if att is None:
                            break
                        captured.append({"uid": str(att.user_id), "status": att.status})
                        if len(captured) >= int(cmd.payload.get("limit", 5)):
                            break
                    return CommandResult(ok=True, output=captured)
                else:
                    raise NotSupported(f"unknown command '{t}'")
            return CommandResult(ok=True, output="ok")
        except NotSupported:
            raise
        except Exception as exc:
            log.error("%s: command %s failed: %s", self.device_id, t, exc)
            return CommandResult(ok=False, error=str(exc))
