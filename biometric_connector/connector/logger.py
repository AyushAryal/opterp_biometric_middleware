"""
connector/logger.py — Centralised rotating log setup.
"""
from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR  = BASE_DIR / "logs"


def setup(level: str = "INFO", max_bytes: int = 5_242_880, backup_count: int = 5) -> None:
    LOG_DIR.mkdir(exist_ok=True)

    fmt = logging.Formatter(
        "%(asctime)s  %(levelname)-8s  %(name)-30s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # Console
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    root.addHandler(ch)

    # connector.log  (general)
    fh = logging.handlers.RotatingFileHandler(
        LOG_DIR / "connector.log",
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)

    # sync.log  (sync events only)
    sh = logging.handlers.RotatingFileHandler(
        LOG_DIR / "sync.log",
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    sh.setFormatter(fmt)
    sh.addFilter(lambda r: r.name.startswith("connector.sync"))
    root.addHandler(sh)
