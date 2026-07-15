"""
connector/tzutil.py — robust timezone resolution.

`zoneinfo.ZoneInfo` needs the IANA tz database, which comes from the OS or the `tzdata`
package. On minimal/Windows environments neither may be present, and even
`ZoneInfo("UTC")` then raises `ZoneInfoNotFoundError`. `get_tz()` never raises: it tries
the requested zone, then UTC via zoneinfo, and finally the stdlib `timezone.utc`
(always available) so the connector keeps running regardless of tzdata.
"""
from __future__ import annotations

import logging
from datetime import timezone

log = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

_warned: set[str] = set()


def _warn(name: str) -> None:
    if name and name != "UTC" and name not in _warned:
        _warned.add(name)
        log.warning("Timezone '%s' unavailable — install the 'tzdata' package "
                    "(pip install tzdata) for correct local times; using UTC for now.", name)


def get_tz(name: str | None):
    """Return a tzinfo for `name`, degrading to UTC if the tz database is missing."""
    name = (name or "UTC").strip() or "UTC"
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
        try:
            tz = ZoneInfo("UTC")
            _warn(name)
            return tz
        except Exception:
            pass
    _warn(name)
    return timezone.utc
