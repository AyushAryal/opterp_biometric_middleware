"""
connector/web/helpers.py — Utility functions for web module.
"""
from pathlib import Path


def tail(path: Path, n: int) -> list[str]:
    """Read last n lines from a file."""
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.readlines()[-n:]
    except Exception:
        return []
