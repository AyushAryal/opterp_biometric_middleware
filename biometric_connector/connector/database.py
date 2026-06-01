"""
connector/database.py — SQLite with WAL, schema migrations, and helpers.
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH  = BASE_DIR / "database" / "biometric.db"

SCHEMA_VERSION = 3

# ---------------------------------------------------------------------------
# Schema DDL
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version  INTEGER PRIMARY KEY,
    applied  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS attendances (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    device_uid    TEXT    NOT NULL,          -- user ID on the ZK device
    employee_id   TEXT,                      -- ERPNext employee ID (matched later)
    punch_time    TEXT    NOT NULL,          -- ISO-8601 UTC
    punch_type    TEXT    NOT NULL CHECK (punch_type IN ('IN','OUT','UNKNOWN')),
    raw_status    INTEGER NOT NULL,          -- raw status byte from device
    device_ip     TEXT    NOT NULL,
    synced        INTEGER NOT NULL DEFAULT 0,
    sync_attempts INTEGER NOT NULL DEFAULT 0,
    synced_at     TEXT,
    frappe_name   TEXT,                      -- name returned by ERPNext after creation
    error_message TEXT,
    created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_attendances_device_time
    ON attendances (device_uid, punch_time, device_ip);

CREATE INDEX IF NOT EXISTS ix_attendances_synced
    ON attendances (synced, sync_attempts);

CREATE TABLE IF NOT EXISTS sync_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT    NOT NULL,
    finished_at TEXT,
    records_fetched INTEGER DEFAULT 0,
    records_new     INTEGER DEFAULT 0,
    records_pushed  INTEGER DEFAULT 0,
    records_failed  INTEGER DEFAULT 0,
    error       TEXT,
    status      TEXT    NOT NULL DEFAULT 'running'  -- running|success|partial|error
);

CREATE TABLE IF NOT EXISTS queue (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    attendance_id INTEGER NOT NULL REFERENCES attendances(id),
    attempts      INTEGER NOT NULL DEFAULT 0,
    next_attempt  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    last_error    TEXT,
    UNIQUE(attendance_id)
);
"""

# ---------------------------------------------------------------------------
# Connection factory
# ---------------------------------------------------------------------------
def _make_conn(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-8000")   # 8 MB
    return conn


@contextmanager
def get_connection(path: Path = DB_PATH) -> Generator[sqlite3.Connection, None, None]:
    conn = _make_conn(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------
def initialise(path: Path = DB_PATH) -> None:
    """Create schema and run any pending migrations."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = _make_conn(path)
    try:
        conn.executescript(SCHEMA_SQL)
        _run_migrations(conn)
        conn.commit()
        log.info("Database initialised at %s", path)
    finally:
        conn.close()


def _current_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute(
            "SELECT MAX(version) AS v FROM schema_version"
        ).fetchone()
        return row["v"] or 0
    except sqlite3.OperationalError:
        return 0


MIGRATIONS: list[tuple[int, str]] = [
    (1, "SELECT 1"),   # baseline
    (2, "ALTER TABLE attendances ADD COLUMN IF NOT EXISTS frappe_name TEXT"),
    (3, "CREATE INDEX IF NOT EXISTS ix_queue_next ON queue(next_attempt)"),
]


def _run_migrations(conn: sqlite3.Connection) -> None:
    current = _current_version(conn)
    for version, sql in MIGRATIONS:
        if version <= current:
            continue
        try:
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_version(version, applied) VALUES (?,?)",
                (version, datetime.now(timezone.utc).isoformat()),
            )
            log.info("Applied migration v%d", version)
        except Exception as exc:
            log.warning("Migration v%d skipped: %s", version, exc)


# ---------------------------------------------------------------------------
# Attendance helpers
# ---------------------------------------------------------------------------
def insert_attendance(
    conn: sqlite3.Connection,
    *,
    device_uid: str,
    punch_time: datetime,
    punch_type: str,
    raw_status: int,
    device_ip: str,
    employee_id: str | None = None,
) -> int | None:
    """
    Insert one attendance record.  Returns the rowid, or None if it's a duplicate.
    """
    pt = punch_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        cur = conn.execute(
            """
            INSERT INTO attendances
                (device_uid, employee_id, punch_time, punch_type, raw_status, device_ip)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (device_uid, employee_id, pt, punch_type, raw_status, device_ip),
        )
        return cur.lastrowid
    except sqlite3.IntegrityError:
        return None   # duplicate


def fetch_pending(conn: sqlite3.Connection, batch: int = 200) -> list[sqlite3.Row]:
    """Return up to `batch` un-synced rows that are due for a retry."""
    return conn.execute(
        """
        SELECT a.*
        FROM   attendances a
        JOIN   queue       q ON q.attendance_id = a.id
        WHERE  a.synced = 0
          AND  q.next_attempt <= strftime('%Y-%m-%dT%H:%M:%SZ','now')
        ORDER BY a.punch_time ASC
        LIMIT  ?
        """,
        (batch,),
    ).fetchall()


def mark_synced(conn: sqlite3.Connection, attendance_id: int, frappe_name: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE attendances SET synced=1, synced_at=?, frappe_name=?, error_message=NULL WHERE id=?",
        (now, frappe_name, attendance_id),
    )
    conn.execute("DELETE FROM queue WHERE attendance_id=?", (attendance_id,))


def mark_failed(
    conn: sqlite3.Connection,
    attendance_id: int,
    error: str,
    next_attempt: datetime,
) -> None:
    conn.execute(
        "UPDATE attendances SET sync_attempts=sync_attempts+1, error_message=? WHERE id=?",
        (error, attendance_id),
    )
    conn.execute(
        """
        INSERT INTO queue(attendance_id, attempts, next_attempt, last_error)
        VALUES (?,1,?,?)
        ON CONFLICT(attendance_id) DO UPDATE SET
            attempts     = attempts + 1,
            next_attempt = excluded.next_attempt,
            last_error   = excluded.last_error
        """,
        (attendance_id, next_attempt.astimezone(timezone.utc).isoformat(), error),
    )


def enqueue(conn: sqlite3.Connection, attendance_id: int) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO queue(attendance_id) VALUES (?)",
        (attendance_id,),
    )


def get_stats(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        """
        SELECT
            COUNT(*)                              AS total,
            SUM(synced)                           AS synced,
            SUM(CASE WHEN synced=0 THEN 1 END)    AS pending,
            SUM(CASE WHEN sync_attempts>=5 THEN 1 END) AS dead_letter
        FROM attendances
        """
    ).fetchone()
    last_run = conn.execute(
        "SELECT * FROM sync_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {
        "total":       row["total"]       or 0,
        "synced":      row["synced"]      or 0,
        "pending":     row["pending"]     or 0,
        "dead_letter": row["dead_letter"] or 0,
        "last_run":    dict(last_run) if last_run else None,
    }
