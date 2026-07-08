"""
connector/drivers — device driver registry.

    build_driver(device_cfg)  →  a ready BiometricDriver instance

Selection is by ``device_cfg["driver"]``. When DEV_MODE is on, every device is
transparently served by the MockDriver so the whole system runs without hardware.
Register a new vendor by adding it to ``_REGISTRY`` (or, later, an entry point).
"""
from __future__ import annotations

import logging
import os

from connector.drivers.base import BiometricDriver
from connector.drivers.hikvision import HikvisionDriver
from connector.drivers.mock import MockDriver
from connector.drivers.zkteco import ZKTecoDriver

log = logging.getLogger(__name__)

DEV_MODE = os.environ.get("DEV_MODE", "").lower() in ("true", "1", "yes")

_REGISTRY: dict[str, type[BiometricDriver]] = {
    ZKTecoDriver.driver_name: ZKTecoDriver,
    HikvisionDriver.driver_name: HikvisionDriver,
    MockDriver.driver_name: MockDriver,
    # "suprema": SupremaDriver,      ← future vendors drop in here
}


def available_drivers() -> list[dict]:
    return [{"name": k, "display_name": v.display_name} for k, v in sorted(_REGISTRY.items())]


def register_driver(cls: type[BiometricDriver]) -> None:
    _REGISTRY[cls.driver_name] = cls


def build_driver(device_cfg: dict) -> BiometricDriver:
    device_id = device_cfg["id"]
    name = "mock" if DEV_MODE else device_cfg.get("driver", "zkteco")

    cls = _REGISTRY.get(name)
    if cls is None:
        raise ValueError(f"Unknown driver '{name}' for device '{device_id}'. "
                         f"Known: {', '.join(sorted(_REGISTRY))}")
    if DEV_MODE and device_cfg.get("driver") not in (None, "mock"):
        log.warning("DEV_MODE: serving device '%s' (%s) via MockDriver", device_id, device_cfg.get("driver"))

    return cls(
        device_id=device_id,
        connection=device_cfg.get("connection", {}),
        timezone=device_cfg.get("timezone", "UTC"),
        options=device_cfg.get("options", {}),
    )
