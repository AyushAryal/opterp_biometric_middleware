"""
connector/device.py — ZK biometric device connection with retry logic.
"""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Generator

log = logging.getLogger(__name__)

try:
    from zk import ZK, const
    from zk.attendance import Attendance
    ZK_AVAILABLE = True
except ImportError:
    ZK_AVAILABLE = False
    log.warning("pyzk not installed — device operations will fail")


# Punch-type mapping (ZK status byte → canonical string)
_PUNCH_MAP: dict[int, str] = {
    0: "IN",
    1: "OUT",
    4: "IN",
    5: "OUT",
}


def map_punch_type(status: int) -> str:
    return _PUNCH_MAP.get(status, "UNKNOWN")


@contextmanager
def open_device(
    ip: str,
    port: int = 4370,
    timeout: int = 10,
    retries: int = 3,
    retry_delay: int = 5,
) -> Generator:
    """
    Context manager that yields a connected ZK connection.

    Retries `retries` times before raising.  Always disconnects cleanly.
    """
    if not ZK_AVAILABLE:
        raise RuntimeError("pyzk is not installed.  Run: pip install pyzk")

    conn = None
    last_exc: Exception | None = None

    for attempt in range(1, retries + 1):
        try:
            zk = ZK(ip, port=port, timeout=timeout, force_udp=False, ommit_ping=False)
            conn = zk.connect()
            log.info("Connected to device %s:%d (attempt %d)", ip, port, attempt)
            break
        except Exception as exc:
            last_exc = exc
            log.warning(
                "Device %s:%d connection attempt %d/%d failed: %s",
                ip, port, attempt, retries, exc,
            )
            if attempt < retries:
                time.sleep(retry_delay)
    else:
        raise ConnectionError(
            f"Could not connect to device {ip}:{port} after {retries} attempts"
        ) from last_exc

    try:
        yield conn
    finally:
        try:
            conn.disconnect()
            log.info("Disconnected from device %s:%d", ip, port)
        except Exception as exc:
            log.warning("Error disconnecting from device: %s", exc)


def fetch_attendance(
    ip: str,
    port: int = 4370,
    timeout: int = 10,
    retries: int = 3,
    retry_delay: int = 5,
) -> list[dict]:
    """
    Fetch all attendance records from the device.

    Returns a list of dicts:
        device_uid, punch_time (datetime UTC), punch_type, raw_status
    """
    with open_device(ip, port, timeout, retries, retry_delay) as conn:
        raw = conn.get_attendance()

    records = []
    for r in raw:
        # ZK timestamps are naive local time on the device; treat as UTC
        punch_time = r.timestamp
        if punch_time.tzinfo is None:
            punch_time = punch_time.replace(tzinfo=timezone.utc)

        records.append(
            {
                "device_uid": str(r.user_id),
                "punch_time": punch_time,
                "punch_type": map_punch_type(r.status),
                "raw_status": r.status,
            }
        )

    log.info("Fetched %d attendance records from device %s", len(records), ip)
    return records


def test_connection(ip: str, port: int = 4370, timeout: int = 10) -> dict:
    """Quick connectivity check without relying on unstable pyzk APIs."""
    try:
        with open_device(ip, port, timeout, retries=1) as conn:

            # safe probes (exist in most forks)
            users = conn.get_users()

            serial = None
            firmware = None

            # try optional attributes safely
            for attr in ["get_serialnumber", "get_serial_number"]:
                if hasattr(conn, attr):
                    try:
                        serial = getattr(conn, attr)()
                        break
                    except Exception:
                        pass

            for attr in ["get_firmware_version", "get_firmware"]:
                if hasattr(conn, attr):
                    try:
                        firmware = getattr(conn, attr)()
                        break
                    except Exception:
                        pass

        return {
            "ok": True,
            "ip": ip,
            "port": port,
            "serial": serial or "unknown",
            "firmware": firmware or "unknown",
            "users": len(users) if users else 0,
        }

    except Exception as exc:
        return {
            "ok": False,
            "ip": ip,
            "port": port,
            "error": str(exc),
        }
