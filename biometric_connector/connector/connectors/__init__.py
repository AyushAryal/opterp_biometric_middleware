"""
connector/connectors — HRMS connector registry.

    build_connector(hrms_cfg)  →  a ready HRMSConnector instance

Selection is by ``hrms_cfg["backend"]``. Frappe HR is the only concrete backend today;
the seam is here so REST/webhook, database, or file-drop backends can be added later
without touching the engine.
"""
from __future__ import annotations

import logging

from connector.connectors.base import HRMSConnector
from connector.connectors.frappe import FrappeConnector

log = logging.getLogger(__name__)

_REGISTRY: dict[str, type[HRMSConnector]] = {
    FrappeConnector.connector_name: FrappeConnector,
    # "rest": RestConnector,        ← future backends drop in here
    # "sqldb": SqlDbConnector,
    # "csv": CsvDropConnector,
}


def available_connectors() -> list[dict]:
    return [{"name": k, "display_name": v.display_name} for k, v in sorted(_REGISTRY.items())]


def register_connector(cls: type[HRMSConnector]) -> None:
    _REGISTRY[cls.connector_name] = cls


def build_connector(hrms_cfg: dict) -> HRMSConnector:
    backend = hrms_cfg.get("backend", "frappe")
    cls = _REGISTRY.get(backend)
    if cls is None:
        raise ValueError(f"Unknown HRMS backend '{backend}'. Known: {', '.join(sorted(_REGISTRY))}")
    return cls(connection=hrms_cfg.get("connection", {}), options=hrms_cfg.get("options", {}))
