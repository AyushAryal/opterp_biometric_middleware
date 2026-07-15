"""
connector/database.py — SQLite (WAL) persistence for the whole connector.

Tables
------
attendances     durable punch buffer (device → HRMS), dedup + retry state
queue           retry schedule for un-synced punches (exponential backoff)
sync_runs       history of every flow run (attendance/provisioning/commands/…)
devices         per-device state (cursors, last-seen, status)
mappings        single source of truth: (device_id, device_uid) → employee_ext_id
enrolled_users  provisioning diff state (what we last pushed to each device)
templates       central biometric-template store (enroll-once ↕)
command_queue   durable queue for control-plane / provisioning commands (↓)

Everything is additive-migration friendly: bump SCHEMA_VERSION and append to MIGRATIONS.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "database" / "biometric.db"

SCHEMA_VERSION = 5

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ','now')"

SCHEMA_TABLES = f"""
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attendances (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id       TEXT    NOT NULL,
    device_uid      TEXT    NOT NULL,
    employee_ext_id TEXT,
    punch_time      TEXT    NOT NULL,                 -- ISO-8601 UTC
    direction       TEXT    NOT NULL DEFAULT 'UNKNOWN',
    raw_status      INTEGER,
    synced          INTEGER NOT NULL DEFAULT 0,
    sync_attempts   INTEGER NOT NULL DEFAULT 0,
    synced_at       TEXT,
    hrms_ref        TEXT,
    error_message   TEXT,
    created_at      TEXT    NOT NULL DEFAULT ({_NOW})
);

CREATE TABLE IF NOT EXISTS queue (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    attendance_id INTEGER NOT NULL REFERENCES attendances(id) ON DELETE CASCADE,
    attempts      INTEGER NOT NULL DEFAULT 0,
    next_attempt  TEXT    NOT NULL DEFAULT ({_NOW}),
    last_error    TEXT,
    UNIQUE(attendance_id)
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type        TEXT    NOT NULL DEFAULT 'attendance',
    device_id       TEXT,
    started_at      TEXT    NOT NULL,
    finished_at     TEXT,
    records_fetched INTEGER DEFAULT 0,
    records_new     INTEGER DEFAULT 0,
    records_pushed  INTEGER DEFAULT 0,
    records_failed  INTEGER DEFAULT 0,
    error           TEXT,
    status          TEXT    NOT NULL DEFAULT 'running'
);

CREATE TABLE IF NOT EXISTS devices (
    device_id          TEXT PRIMARY KEY,
    driver             TEXT,
    status             TEXT DEFAULT 'unknown',       -- online|offline|error|unknown
    last_seen_at       TEXT,
    last_attendance_at TEXT,
    last_provision_at  TEXT,
    last_error         TEXT,
    info_json          TEXT
);

CREATE TABLE IF NOT EXISTS mappings (
    device_id       TEXT NOT NULL,                    -- '*' = applies to all devices
    device_uid      TEXT NOT NULL,
    employee_ext_id TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'manual',   -- manual|hrms|auto
    updated_at      TEXT NOT NULL DEFAULT ({_NOW}),
    PRIMARY KEY (device_id, device_uid)
);

CREATE TABLE IF NOT EXISTS enrolled_users (
    device_id       TEXT NOT NULL,
    device_uid      TEXT NOT NULL,
    employee_ext_id TEXT,
    name_hash       TEXT,
    template_hash   TEXT,
    synced_at       TEXT NOT NULL DEFAULT ({_NOW}),
    PRIMARY KEY (device_id, device_uid)
);

CREATE TABLE IF NOT EXISTS templates (
    employee_ext_id TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'fp',
    finger_index    INTEGER NOT NULL DEFAULT 0,
    data            TEXT NOT NULL,
    algo_version    TEXT DEFAULT '',
    hash            TEXT,
    updated_at      TEXT NOT NULL DEFAULT ({_NOW}),
    PRIMARY KEY (employee_ext_id, kind, finger_index)
);

CREATE TABLE IF NOT EXISTS command_queue (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id    TEXT    NOT NULL,
    type         TEXT    NOT NULL,
    payload      TEXT    DEFAULT '{{}}',
    status       TEXT    NOT NULL DEFAULT 'pending',  -- pending|running|done|error
    attempts     INTEGER NOT NULL DEFAULT 0,
    next_attempt TEXT    NOT NULL DEFAULT ({_NOW}),
    result       TEXT,
    created_by   TEXT,
    created_at   TEXT    NOT NULL DEFAULT ({_NOW})
);
"""

# Indexes are created AFTER migrations so they can reference columns that migrations
# add to a pre-existing (old-schema) attendances/sync_runs table.
SCHEMA_INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS ux_att_device_uid_time ON attendances (device_id, device_uid, punch_time);
CREATE INDEX IF NOT EXISTS ix_att_synced ON attendances (synced, sync_attempts);
CREATE INDEX IF NOT EXISTS ix_att_device ON attendances (device_id);
CREATE INDEX IF NOT EXISTS ix_queue_next ON queue (next_attempt);
CREATE INDEX IF NOT EXISTS ix_runs_recent ON sync_runs (id DESC);
CREATE INDEX IF NOT EXISTS ix_cmd_status ON command_queue (status, next_attempt);
"""


# ── connection ──────────────────────────────────────────────────
def _make_conn(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), detect_types=sqlite3.PARSE_DECLTYPES, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-8000")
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


# ── migrations ──────────────────────────────────────────────────
def initialise(path: Path = DB_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = _make_conn(path)
    try:
        conn.executescript(SCHEMA_TABLES)   # tables first (old table keeps its columns)
        _run_migrations(conn)               # add any missing columns to an old table
        conn.executescript(SCHEMA_INDEXES)  # indexes last — can now reference new columns
        conn.commit()
        log.info("Database initialised at %s (schema v%d)", path, SCHEMA_VERSION)
    finally:
        conn.close()


def _has_column(conn, table: str, col: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(r["name"] == col for r in rows)


def _current_version(conn) -> int:
    try:
        row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
        return row["v"] or 0
    except sqlite3.OperationalError:
        return 0


def _run_migrations(conn) -> None:
    """Bring an older DB (flat single-device schema) up to the current one."""
    current = _current_version(conn)

    if current < 4:
        # Old 'attendances' used device_ip + punch_type; add the new columns and backfill.
        if _has_column(conn, "attendances", "device_ip"):
            for col, ddl in [
                ("device_id", "ALTER TABLE attendances ADD COLUMN device_id TEXT"),
                ("employee_ext_id", "ALTER TABLE attendances ADD COLUMN employee_ext_id TEXT"),
                ("direction", "ALTER TABLE attendances ADD COLUMN direction TEXT DEFAULT 'UNKNOWN'"),
                ("hrms_ref", "ALTER TABLE attendances ADD COLUMN hrms_ref TEXT"),
            ]:
                if not _has_column(conn, "attendances", col):
                    try:
                        conn.execute(ddl)
                    except Exception as exc:
                        log.warning("migrate attendances.%s: %s", col, exc)
            try:
                conn.execute("UPDATE attendances SET device_id = device_ip WHERE device_id IS NULL")
                conn.execute("UPDATE attendances SET employee_ext_id = employee_id "
                             "WHERE employee_ext_id IS NULL AND employee_id IS NOT NULL")
                conn.execute("UPDATE attendances SET direction = punch_type WHERE direction = 'UNKNOWN'")
                conn.execute("UPDATE attendances SET hrms_ref = frappe_name WHERE hrms_ref IS NULL")
            except Exception as exc:
                log.warning("migrate backfill: %s", exc)
        for col, ddl in [
            ("job_type", "ALTER TABLE sync_runs ADD COLUMN job_type TEXT DEFAULT 'attendance'"),
            ("device_id", "ALTER TABLE sync_runs ADD COLUMN device_id TEXT"),
        ]:
            if not _has_column(conn, "sync_runs", col):
                try:
                    conn.execute(ddl)
                except Exception as exc:
                    log.warning("migrate sync_runs.%s: %s", col, exc)
        _stamp(conn, 4)

    if current < 5:
        # Legacy cleanup: the old schema's punch_type/device_ip were NOT NULL with no
        # default, so every new insert (which doesn't set them) failed the constraint and
        # returned None — looking like a duplicate. And the old unique index ignored
        # device_id (wrong for multi-device). Drop both. Data was backfilled into the new
        # columns in the v4 migration.
        try:
            conn.execute("DROP INDEX IF EXISTS ux_attendances_device_time")
        except Exception as exc:
            log.warning("drop legacy index: %s", exc)
        for col in ("punch_type", "device_ip", "employee_id", "frappe_name"):
            if _has_column(conn, "attendances", col):
                try:
                    conn.execute(f"ALTER TABLE attendances DROP COLUMN {col}")
                except Exception as exc:
                    log.warning("drop legacy column %s (needs SQLite ≥3.35): %s", col, exc)
        _stamp(conn, 5)


def _stamp(conn, version: int) -> None:
    conn.execute("INSERT OR IGNORE INTO schema_version(version, applied) VALUES (?,?)",
                 (version, datetime.now(timezone.utc).isoformat()))


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_dt(s):
    if not s:
        return None
    if isinstance(s, datetime):
        return s
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None


# ── attendance ──────────────────────────────────────────────────
def insert_punch(conn, *, device_id, device_uid, punch_time, direction,
                 raw_status=None, employee_ext_id=None) -> int | None:
    try:
        cur = conn.execute(
            """INSERT INTO attendances
               (device_id, device_uid, employee_ext_id, punch_time, direction, raw_status)
               VALUES (?,?,?,?,?,?)""",
            (device_id, device_uid, employee_ext_id, _iso(punch_time),
             getattr(direction, "value", direction), raw_status),
        )
        return cur.lastrowid
    except sqlite3.IntegrityError:
        return None


def enqueue(conn, attendance_id: int) -> None:
    conn.execute("INSERT OR IGNORE INTO queue(attendance_id) VALUES (?)", (attendance_id,))


def fetch_pending(conn, batch: int = 200, device_id: str | None = None):
    sql = """SELECT a.* FROM attendances a JOIN queue q ON q.attendance_id = a.id
             WHERE a.synced = 0 AND q.next_attempt <= strftime('%Y-%m-%dT%H:%M:%SZ','now')"""
    params: list = []
    if device_id:
        sql += " AND a.device_id = ?"
        params.append(device_id)
    sql += " ORDER BY a.punch_time ASC LIMIT ?"
    params.append(batch)
    return conn.execute(sql, params).fetchall()


def set_employee(conn, attendance_id: int, ext_id: str) -> None:
    conn.execute("UPDATE attendances SET employee_ext_id=? WHERE id=?", (ext_id, attendance_id))


def mark_synced(conn, attendance_id: int, hrms_ref: str | None) -> None:
    conn.execute(
        "UPDATE attendances SET synced=1, synced_at=?, hrms_ref=?, error_message=NULL WHERE id=?",
        (datetime.now(timezone.utc).isoformat(), hrms_ref, attendance_id),
    )
    conn.execute("DELETE FROM queue WHERE attendance_id=?", (attendance_id,))


def mark_failed(conn, attendance_id: int, error: str, next_attempt: datetime) -> None:
    conn.execute("UPDATE attendances SET sync_attempts=sync_attempts+1, error_message=? WHERE id=?",
                 (error, attendance_id))
    conn.execute(
        """INSERT INTO queue(attendance_id, attempts, next_attempt, last_error)
           VALUES (?,1,?,?)
           ON CONFLICT(attendance_id) DO UPDATE SET
             attempts=attempts+1, next_attempt=excluded.next_attempt, last_error=excluded.last_error""",
        (attendance_id, _iso(next_attempt), error),
    )


def get_stats(conn, device_id: str | None = None) -> dict:
    where = "WHERE device_id = ?" if device_id else ""
    params = (device_id,) if device_id else ()
    row = conn.execute(f"""
        SELECT COUNT(*) total,
               COALESCE(SUM(synced),0) synced,
               COALESCE(SUM(CASE WHEN synced=0 THEN 1 END),0) pending,
               COALESCE(SUM(CASE WHEN sync_attempts>=5 AND synced=0 THEN 1 END),0) dead_letter
        FROM attendances {where}""", params).fetchone()
    last = conn.execute(
        "SELECT * FROM sync_runs WHERE job_type='attendance' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {
        "total": row["total"], "synced": row["synced"],
        "pending": row["pending"], "dead_letter": row["dead_letter"],
        "last_run": dict(last) if last else None,
    }


def list_attendances(conn, limit=100, offset=0, device_id=None, synced=None,
                     direction=None, uid=None, since=None, until=None) -> tuple[list[dict], int]:
    clauses, params = [], []
    if device_id:
        clauses.append("device_id = ?"); params.append(device_id)
    if synced is not None:
        clauses.append("synced = ?"); params.append(1 if synced else 0)
    if direction:
        clauses.append("direction = ?"); params.append(direction)
    if uid:
        clauses.append("device_uid LIKE ?"); params.append(f"%{uid}%")
    if since:
        clauses.append("punch_time >= ?"); params.append(since)
    if until:
        clauses.append("punch_time <= ?"); params.append(until + "T23:59:59Z" if len(until) == 10 else until)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    total = conn.execute(f"SELECT COUNT(*) c FROM attendances {where}", params).fetchone()["c"]
    rows = conn.execute(
        f"""SELECT id, device_id, device_uid, employee_ext_id, punch_time, direction,
                   synced, hrms_ref, error_message, created_at
            FROM attendances {where} ORDER BY punch_time DESC LIMIT ? OFFSET ?""",
        (*params, limit, offset),
    ).fetchall()
    return [dict(r) for r in rows], total


def distinct_device_ids(conn) -> list[str]:
    return [r["device_id"] for r in
            conn.execute("SELECT DISTINCT device_id FROM attendances ORDER BY device_id").fetchall()]


def attendance_activity(conn, days: int = 14) -> list[dict]:
    """Punches ingested per day (by server ingest time), synced vs total — for charts."""
    cutoff = f"-{int(days)} days"
    rows = conn.execute(
        """SELECT substr(created_at,1,10) d, COUNT(*) total, COALESCE(SUM(synced),0) synced
           FROM attendances
           WHERE created_at >= strftime('%Y-%m-%dT00:00:00Z','now',?)
           GROUP BY d ORDER BY d""",
        (cutoff,),
    ).fetchall()
    return [dict(r) for r in rows]


def device_breakdown(conn) -> dict[str, dict]:
    """Per-device totals for quick stat surfacing."""
    rows = conn.execute(
        """SELECT device_id,
                  COUNT(*) total,
                  COALESCE(SUM(synced),0) synced,
                  COALESCE(SUM(CASE WHEN synced=0 THEN 1 END),0) pending
           FROM attendances GROUP BY device_id"""
    ).fetchall()
    return {r["device_id"]: dict(r) for r in rows}


# ── devices ─────────────────────────────────────────────────────
def upsert_device(conn, device_id: str, driver: str) -> None:
    conn.execute(
        """INSERT INTO devices(device_id, driver) VALUES (?,?)
           ON CONFLICT(device_id) DO UPDATE SET driver=excluded.driver""",
        (device_id, driver),
    )


def touch_device(conn, device_id: str, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE devices SET {cols} WHERE device_id=?", (*fields.values(), device_id))


def list_devices(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM devices ORDER BY device_id").fetchall()]


def get_device(conn, device_id: str) -> dict | None:
    r = conn.execute("SELECT * FROM devices WHERE device_id=?", (device_id,)).fetchone()
    return dict(r) if r else None


# ── mappings ────────────────────────────────────────────────────
def get_mapping(conn, device_id: str, device_uid: str) -> str | None:
    r = conn.execute(
        "SELECT employee_ext_id FROM mappings WHERE device_uid=? AND device_id IN (?, '*') "
        "ORDER BY (device_id=?) DESC LIMIT 1",
        (device_uid, device_id, device_id),
    ).fetchone()
    return r["employee_ext_id"] if r else None


def set_mapping(conn, device_id: str, device_uid: str, ext_id: str, source="manual") -> None:
    conn.execute(
        """INSERT INTO mappings(device_id, device_uid, employee_ext_id, source, updated_at)
           VALUES (?,?,?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))
           ON CONFLICT(device_id, device_uid) DO UPDATE SET
             employee_ext_id=excluded.employee_ext_id, source=excluded.source,
             updated_at=excluded.updated_at""",
        (device_id, device_uid, ext_id, source),
    )


def delete_mapping(conn, device_id: str, device_uid: str) -> bool:
    cur = conn.execute("DELETE FROM mappings WHERE device_id=? AND device_uid=?", (device_id, device_uid))
    return cur.rowcount > 0


def list_mappings(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM mappings ORDER BY device_id, device_uid").fetchall()]


def unmapped_uids(conn, device_id: str | None = None) -> list[dict]:
    """Distinct device uids seen in attendance that resolve to no employee."""
    where = "WHERE a.employee_ext_id IS NULL"
    params: list = []
    if device_id:
        where += " AND a.device_id = ?"; params.append(device_id)
    return [dict(r) for r in conn.execute(
        f"""SELECT a.device_id, a.device_uid, COUNT(*) punches, MAX(a.punch_time) last_seen
            FROM attendances a
            LEFT JOIN mappings m ON m.device_uid=a.device_uid AND m.device_id IN (a.device_id,'*')
            {where} AND m.employee_ext_id IS NULL
            GROUP BY a.device_id, a.device_uid ORDER BY punches DESC""", params).fetchall()]


# ── enrolled users (provisioning diff) ──────────────────────────
def list_enrolled(conn, device_id: str) -> dict[str, dict]:
    rows = conn.execute("SELECT * FROM enrolled_users WHERE device_id=?", (device_id,)).fetchall()
    return {r["device_uid"]: dict(r) for r in rows}


def upsert_enrolled(conn, device_id, device_uid, ext_id, name_hash, template_hash=None) -> None:
    conn.execute(
        """INSERT INTO enrolled_users(device_id, device_uid, employee_ext_id, name_hash, template_hash, synced_at)
           VALUES (?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))
           ON CONFLICT(device_id, device_uid) DO UPDATE SET
             employee_ext_id=excluded.employee_ext_id, name_hash=excluded.name_hash,
             template_hash=excluded.template_hash, synced_at=excluded.synced_at""",
        (device_id, device_uid, ext_id, name_hash, template_hash),
    )


def delete_enrolled(conn, device_id, device_uid) -> None:
    conn.execute("DELETE FROM enrolled_users WHERE device_id=? AND device_uid=?", (device_id, device_uid))


# ── templates central store ─────────────────────────────────────
def upsert_template(conn, ext_id, kind, finger_index, data, algo_version="", thash=None) -> None:
    conn.execute(
        """INSERT INTO templates(employee_ext_id, kind, finger_index, data, algo_version, hash, updated_at)
           VALUES (?,?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))
           ON CONFLICT(employee_ext_id, kind, finger_index) DO UPDATE SET
             data=excluded.data, algo_version=excluded.algo_version, hash=excluded.hash,
             updated_at=excluded.updated_at""",
        (ext_id, kind, finger_index, data, algo_version, thash),
    )


def get_templates_for(conn, ext_id) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM templates WHERE employee_ext_id=? ORDER BY kind, finger_index", (ext_id,)).fetchall()]


# ── command queue ───────────────────────────────────────────────
def enqueue_command(conn, device_id: str, ctype: str, payload: dict | None = None, created_by="system") -> int:
    cur = conn.execute(
        "INSERT INTO command_queue(device_id, type, payload, created_by) VALUES (?,?,?,?)",
        (device_id, ctype, json.dumps(payload or {}), created_by),
    )
    return cur.lastrowid


def fetch_due_commands(conn, limit=20) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT * FROM command_queue
           WHERE status='pending' AND next_attempt <= strftime('%Y-%m-%dT%H:%M:%SZ','now')
           ORDER BY id ASC LIMIT ?""", (limit,)).fetchall()]


def mark_command(conn, cmd_id: int, status: str, result=None) -> None:
    conn.execute(
        "UPDATE command_queue SET status=?, result=?, attempts=attempts+1 WHERE id=?",
        (status, json.dumps(result) if result is not None else None, cmd_id),
    )


def list_commands(conn, limit=50, device_id=None) -> list[dict]:
    where, params = ("WHERE device_id=?", [device_id]) if device_id else ("", [])
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM command_queue {where} ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()]


# ── sync runs ───────────────────────────────────────────────────
def save_run(summary: dict) -> None:
    """Persist a completed flow run. Opens its own connection (call after your write txn)."""
    try:
        with get_connection() as conn:
            conn.execute(
                """INSERT INTO sync_runs
                   (job_type, device_id, started_at, finished_at, records_fetched,
                    records_new, records_pushed, records_failed, error, status)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (summary.get("job_type", "attendance"), summary.get("device_id"),
                 summary.get("started_at"), summary.get("finished_at") or datetime.now(timezone.utc).isoformat(),
                 summary.get("records_fetched", 0), summary.get("records_new", 0),
                 summary.get("records_pushed", 0), summary.get("records_failed", 0),
                 summary.get("error"), summary.get("status", "error")),
            )
    except Exception as exc:
        log.error("Failed to save sync run: %s", exc)


def recent_runs(conn, limit=20, job_type=None) -> list[dict]:
    where, params = ("WHERE job_type=?", [job_type]) if job_type else ("", [])
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM sync_runs {where} ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()]
