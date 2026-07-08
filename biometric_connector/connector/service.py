"""
connector/service.py — thin compatibility shim.

The real service loop now lives in connector.orchestrator. This module is kept so
existing entry points (and the systemd unit) keep working.
"""
from __future__ import annotations

from connector.orchestrator import run

__all__ = ["run"]
