"""
connector/drivers/base.py — the device abstraction seam.

Every biometric device — regardless of vendor, protocol, or feature set — is reached
through a ``BiometricDriver``. A driver declares what it can do via ``capabilities()``;
the engine only calls methods the driver advertises support for. Unsupported operations
raise ``NotSupported`` so a half-implemented driver fails loudly rather than silently.

Adding a new vendor = one subclass + a registry entry. No engine changes.
"""
from __future__ import annotations

import logging
from datetime import datetime

from connector.models import (
    BioTemplate,
    Capabilities,
    CommandResult,
    ConnResult,
    DeviceCommand,
    DeviceInfo,
    DeviceUser,
    NotSupported,
    PunchEvent,
)

log = logging.getLogger(__name__)


class BiometricDriver:
    """Abstract base for all device drivers.

    Subclasses MUST implement ``capabilities`` and ``test_connection``, plus whichever
    flow methods their ``capabilities()`` advertises. Everything else defaults to
    raising ``NotSupported``.
    """

    #: short registry key, e.g. "zkteco"
    driver_name: str = "base"
    #: human label for the UI
    display_name: str = "Generic Device"

    def __init__(
        self,
        device_id: str,
        connection: dict,
        *,
        timezone: str = "UTC",
        options: dict | None = None,
    ) -> None:
        self.device_id = device_id
        self.connection = connection or {}
        self.timezone = timezone
        self.options = options or {}

    # ── identity ────────────────────────────────────────────────
    def capabilities(self) -> Capabilities:
        raise NotImplementedError

    def test_connection(self) -> ConnResult:
        raise NotImplementedError

    def device_info(self) -> DeviceInfo:
        return DeviceInfo(device_id=self.device_id)

    # ── attendance (device → HRMS) ──────────────────────────────
    def fetch_attendance(self, since: datetime | None = None) -> list[PunchEvent]:
        raise NotSupported(f"{self.driver_name}: fetch_attendance not supported")

    def clear_attendance(self) -> None:
        raise NotSupported(f"{self.driver_name}: clear_attendance not supported")

    # ── users / provisioning (HRMS → device) ────────────────────
    def list_users(self) -> list[DeviceUser]:
        raise NotSupported(f"{self.driver_name}: list_users not supported")

    def upsert_user(self, user: DeviceUser) -> None:
        raise NotSupported(f"{self.driver_name}: upsert_user not supported")

    def delete_user(self, uid: str) -> None:
        raise NotSupported(f"{self.driver_name}: delete_user not supported")

    # ── biometric templates (↕) ─────────────────────────────────
    def get_templates(self, uid: str) -> list[BioTemplate]:
        raise NotSupported(f"{self.driver_name}: get_templates not supported")

    def set_templates(self, uid: str, templates: list[BioTemplate]) -> None:
        raise NotSupported(f"{self.driver_name}: set_templates not supported")

    # ── commands / control (↓) ──────────────────────────────────
    def execute(self, cmd: DeviceCommand) -> CommandResult:
        raise NotSupported(f"{self.driver_name}: command '{cmd.type}' not supported")

    # ── convenience ─────────────────────────────────────────────
    def supports(self, feature) -> bool:
        return self.capabilities().has(feature)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} device_id={self.device_id!r}>"
