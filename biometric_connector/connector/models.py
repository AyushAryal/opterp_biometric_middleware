"""
connector/models.py — Canonical, vendor-neutral domain model.

This is the lingua franca between the two abstraction seams:

    BiometricDriver  ──(canonical model)──  HRMSConnector

Nothing in here knows about ZK status bytes or Frappe doctypes. Drivers translate
device-native data *up* into these types; connectors translate them *down* into
whatever the HRMS expects. The sync engine only ever touches canonical types.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from enum import Enum
from typing import Any


# ───────────────────────────────────────────────────────────── enums

class Direction(str, Enum):
    """Punch direction, normalized across every device vendor."""
    IN = "IN"
    OUT = "OUT"
    UNKNOWN = "UNKNOWN"


class Feature(str, Enum):
    """Coarse capabilities a driver/connector may advertise."""
    ATTENDANCE_READ = "attendance_read"
    ATTENDANCE_CLEAR = "attendance_clear"
    USERS_READ = "users_read"
    USERS_WRITE = "users_write"          # provisioning ↓
    TEMPLATES_READ = "templates_read"
    TEMPLATES_WRITE = "templates_write"  # enroll-once ↕


class CommandType(str, Enum):
    """Control-plane operations that may be issued to a device."""
    RESTART = "restart"
    SET_TIME = "set_time"
    CLEAR_ATTENDANCE = "clear_attendance"
    OPEN_DOOR = "open_door"
    LIVE_CAPTURE = "live_capture"
    ENABLE = "enable"
    DISABLE = "disable"
    SYNC_USERS = "sync_users"            # trigger a provisioning pass for this device


# ───────────────────────────────────────────────────────────── capabilities

@dataclass(frozen=True)
class Capabilities:
    """
    What a device (or connector) can actually do.

    The engine consults this before scheduling any flow — a fingerprint reader that
    only stores punches will advertise ``{ATTENDANCE_READ}`` and nothing else, and the
    engine simply never attempts provisioning against it. This is what makes "millions
    of heterogeneous devices" tractable behind one engine.
    """
    features: frozenset[str] = field(default_factory=frozenset)
    commands: frozenset[str] = field(default_factory=frozenset)

    def has(self, feature: str | Feature) -> bool:
        return str(getattr(feature, "value", feature)) in self.features

    def can(self, command: str | CommandType) -> bool:
        return str(getattr(command, "value", command)) in self.commands

    def to_dict(self) -> dict:
        return {"features": sorted(self.features), "commands": sorted(self.commands)}

    @classmethod
    def of(cls, features=(), commands=()) -> "Capabilities":
        norm = lambda xs: frozenset(str(getattr(x, "value", x)) for x in xs)
        return cls(features=norm(features), commands=norm(commands))


# ───────────────────────────────────────────────────────────── device-side types

@dataclass
class PunchEvent:
    """One raw attendance punch, as read from a device."""
    device_id: str
    device_uid: str
    timestamp: datetime            # tz-aware, UTC
    direction: Direction = Direction.UNKNOWN
    raw_status: int | None = None
    raw: dict = field(default_factory=dict)


@dataclass
class DeviceUser:
    """A user enrolled on a device (the device's own view of a person)."""
    uid: str
    name: str
    privilege: int = 0
    password: str = ""
    card: str = ""
    group_id: str | None = None
    template_count: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BioTemplate:
    """A biometric template blob (fingerprint/face/palm/card) for a device user."""
    uid: str
    kind: str = "fp"               # fp | face | palm | card
    finger_index: int = 0
    data: str = ""                 # base64-encoded
    algo_version: str = ""
    size: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DeviceInfo:
    device_id: str
    serial: str = "unknown"
    firmware: str = "unknown"
    platform: str = ""
    user_count: int = 0
    attendance_count: int = 0
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ConnResult:
    ok: bool
    device_id: str | None = None
    error: str | None = None
    info: DeviceInfo | None = None
    latency_ms: float | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


# ───────────────────────────────────────────────────────────── HRMS-side types

@dataclass
class CanonicalEmployee:
    """An HRMS employee, normalized. ``ext_id`` is the HRMS primary key."""
    ext_id: str
    name: str
    code: str = ""                 # employee number / preferred device id
    active: bool = True
    department: str = ""
    device_uids: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k != "raw"}


@dataclass
class CanonicalCheckin:
    """A punch resolved to an HRMS employee, ready to push."""
    employee_ext_id: str
    timestamp: datetime
    direction: Direction
    device_id: str
    device_uid: str


@dataclass
class PushResult:
    ok: bool
    ref: str | None = None         # created document reference in the HRMS
    duplicate: bool = False
    error: str | None = None


@dataclass
class CheckinChange:
    """An HRMS-side edit/delete of a checkin (corrections flow ↓)."""
    employee_ext_id: str
    timestamp: datetime
    op: str                        # "edit" | "delete"
    ref: str | None = None


# ───────────────────────────────────────────────────────────── command types

@dataclass
class DeviceCommand:
    type: str
    device_id: str
    payload: dict = field(default_factory=dict)


@dataclass
class CommandResult:
    ok: bool
    output: Any = None
    error: str | None = None


# ───────────────────────────────────────────────────────────── exceptions

class DriverError(Exception):
    """Raised by a driver when a device operation fails."""


class NotSupported(DriverError):
    """Raised when an operation isn't supported by this driver/device."""


class ConnectorError(Exception):
    """Raised by an HRMS connector when a backend operation fails."""
