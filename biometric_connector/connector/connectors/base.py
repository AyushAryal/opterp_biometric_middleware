"""
connector/connectors/base.py — the HRMS abstraction seam.

Every HRMS backend (Frappe HR today; REST/DB/file drops later) is reached through an
``HRMSConnector``. Like drivers, connectors advertise ``capabilities()`` so the engine
skips reverse flows a backend can't support (e.g. a write-only CSV drop can't
``list_employees``). Everything the connector receives/returns is canonical.
"""
from __future__ import annotations

import logging
from datetime import datetime

from connector.models import (
    Capabilities,
    CanonicalCheckin,
    CanonicalEmployee,
    CheckinChange,
    ConnResult,
    ConnectorError,
    PushResult,
)

log = logging.getLogger(__name__)


class HRMSConnector:
    connector_name: str = "base"
    display_name: str = "Generic HRMS"

    def __init__(self, connection: dict, options: dict | None = None) -> None:
        self.connection = connection or {}
        self.options = options or {}

    # ── identity ────────────────────────────────────────────────
    def capabilities(self) -> Capabilities:
        raise NotImplementedError

    def test_connection(self) -> ConnResult:
        raise NotImplementedError

    # ── attendance sink (device → HRMS) ─────────────────────────
    def push_checkin(self, event: CanonicalCheckin) -> PushResult:
        raise ConnectorError(f"{self.connector_name}: push_checkin not supported")

    def push_checkins_bulk(self, events: list[CanonicalCheckin]) -> list[PushResult]:
        return [self.push_checkin(e) for e in events]

    # ── employee source (HRMS → device provisioning) ────────────
    def list_employees(self, changed_since: datetime | None = None) -> list[CanonicalEmployee]:
        raise ConnectorError(f"{self.connector_name}: list_employees not supported")

    def get_employee(self, ext_id: str) -> CanonicalEmployee | None:
        raise ConnectorError(f"{self.connector_name}: get_employee not supported")

    def resolve_employee(self, device_id: str, device_uid: str) -> str | None:
        """Return the HRMS employee ext_id enrolled with this device uid, if any."""
        raise ConnectorError(f"{self.connector_name}: resolve_employee not supported")

    def set_device_uid(self, ext_id: str, device_uid: str) -> bool:
        """Write the device uid back onto the HRMS employee (close the mapping loop)."""
        raise ConnectorError(f"{self.connector_name}: set_device_uid not supported")

    # ── corrections (HRMS → device) ─────────────────────────────
    def list_checkin_changes(self, since: datetime) -> list[CheckinChange]:
        raise ConnectorError(f"{self.connector_name}: list_checkin_changes not supported")

    # ── convenience ─────────────────────────────────────────────
    def supports(self, feature) -> bool:
        return self.capabilities().has(feature)
