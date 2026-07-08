"""
config/manager.py — load, migrate, validate, and encrypt configuration.

Priority (highest → lowest):  env vars (BIOMETRIC_*)  →  config.json  →  defaults

The config shape is now a **fleet**: a list of ``devices`` + one ``hrms`` backend +
per-flow ``sync`` settings. Old single-device configs (``device{}`` / ``frappe{}``) are
migrated transparently on load, so existing installs keep working.

Secrets (HRMS api key/secret, web password/secret_key, per-device comm passwords) are
Fernet-encrypted on disk; the key lives in config/secret.key (chmod 600, git-ignored).
"""
from __future__ import annotations

import copy
import json
import logging
import os
import stat
import sys
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "config.json"
KEY_FILE = CONFIG_DIR / "secret.key"

# ── defaults ────────────────────────────────────────────────────
DEVICE_DEFAULT: dict[str, Any] = {
    "id": "device-1",
    "driver": "zkteco",
    "enabled": True,
    "connection": {"ip": "192.168.1.190", "port": 4370, "timeout": 10, "retries": 3, "retry_delay": 5,
                   "username": "", "password": ""},
    "timezone": "",  # inherits site.timezone when blank
    "flows": {"attendance": True, "provisioning": False, "templates": False},
    "options": {},
}

DEFAULTS: dict[str, Any] = {
    "site": {"name": "Default Site", "timezone": "UTC"},
    "devices": [copy.deepcopy(DEVICE_DEFAULT)],
    "hrms": {
        "backend": "frappe",
        "connection": {"url": "", "api_key": "", "api_secret": ""},
        "options": {
            "checkin_doctype": "Employee Checkin",
            "employee_doctype": "Employee",
            "device_id_field": "attendance_device_id",
            "skip_auto_attendance": 1,
            "timezone": "",  # inherits site.timezone when blank
            "timeout": 30, "max_retries": 5, "backoff_factor": 2,
        },
    },
    "sync": {
        "attendance": {"interval_seconds": 60, "batch_size": 200, "clear_device_after_sync": False},
        "provisioning": {"interval_seconds": 3600, "delete_stale": False, "write_back_device_id": True},
        "templates": {"interval_seconds": 3600},
        "commands": {"poll_seconds": 15},
        "corrections": {"enabled": False, "interval_seconds": 3600},
    },
    "web": {"enabled": True, "host": "0.0.0.0", "port": 5000, "username": "admin", "password": "", "secret_key": ""},
    "logging": {"level": "INFO", "max_bytes": 5242880, "backup_count": 5},
    "platform": {"autostart": False, "windows_task_name": "BiometricConnector"},
}


# ── encryption ──────────────────────────────────────────────────
def _get_fernet():
    from cryptography.fernet import Fernet
    if not KEY_FILE.exists():
        KEY_FILE.write_bytes(Fernet.generate_key())
        _secure_key_file(KEY_FILE)
        log.info("Generated new encryption key at %s", KEY_FILE)
    return Fernet(KEY_FILE.read_bytes())


def _secure_key_file(path: Path) -> None:
    if _IS_WINDOWS:
        try:
            import subprocess
            subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r",
                            f"{os.environ.get('USERNAME','User')}:(R)"], check=False, capture_output=True)
        except Exception as exc:
            log.warning("icacls failed: %s", exc)
    else:
        try:
            path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except Exception as exc:
            log.warning("chmod key file failed: %s", exc)


def encrypt_value(pt: str) -> str:
    return "ENC:" + _get_fernet().encrypt(pt.encode()).decode()


def decrypt_value(v: str) -> str:
    if not isinstance(v, str) or not v.startswith("ENC:"):
        return v
    return _get_fernet().decrypt(v[4:].encode()).decode()


def _secret_slots(cfg: dict) -> list[dict]:
    """Return {container, key} for every secret field, resolved against the given cfg."""
    slots = []
    hc = cfg.get("hrms", {}).get("connection")
    if isinstance(hc, dict):
        slots += [{"c": hc, "k": "api_key"}, {"c": hc, "k": "api_secret"}]
    web = cfg.get("web")
    if isinstance(web, dict):
        slots += [{"c": web, "k": "password"}, {"c": web, "k": "secret_key"}]
    for d in cfg.get("devices", []) or []:
        conn = d.get("connection")
        if isinstance(conn, dict) and "password" in conn:
            slots.append({"c": conn, "k": "password"})
    return slots


# ── merge / migrate / normalize ─────────────────────────────────
def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _looks_old(file_cfg: dict) -> bool:
    return "devices" not in file_cfg and ("device" in file_cfg or "frappe" in file_cfg)


def migrate_old(file_cfg: dict) -> dict:
    """Convert the legacy single-device / frappe{} shape to the fleet shape."""
    old_dev = file_cfg.get("device", {})
    old_frp = file_cfg.get("frappe", {})
    old_sync = file_cfg.get("sync", {})
    tz = file_cfg.get("site", {}).get("timezone", "UTC")

    new: dict[str, Any] = {
        "site": {"name": "Default Site", "timezone": tz},
        "devices": [{
            "id": "device-1", "driver": "zkteco", "enabled": True,
            "connection": {k: old_dev.get(k) for k in
                           ("ip", "port", "timeout", "retries", "retry_delay") if k in old_dev},
            "timezone": "", "flows": {"attendance": True, "provisioning": False, "templates": False},
            "options": {},
        }],
        "hrms": {
            "backend": "frappe",
            "connection": {k: old_frp.get(k, "") for k in ("url", "api_key", "api_secret")},
            "options": {
                "timeout": old_frp.get("timeout", 30),
                "max_retries": old_frp.get("max_retries", 5),
                "backoff_factor": old_frp.get("backoff_factor", 2),
            },
        },
        "sync": {"attendance": {
            "interval_seconds": old_sync.get("interval_seconds", 60),
            "batch_size": old_sync.get("batch_size", 200),
        }},
    }
    for keep in ("web", "logging", "platform"):
        if keep in file_cfg:
            new[keep] = file_cfg[keep]
    log.info("Migrated legacy config → fleet shape")
    return new


def _normalize(cfg: dict) -> dict:
    """Fill per-device defaults and propagate site timezone where blank."""
    site_tz = cfg.get("site", {}).get("timezone") or "UTC"
    devices = []
    for i, d in enumerate(cfg.get("devices", []) or []):
        merged = _deep_merge(DEVICE_DEFAULT, d)
        if not merged.get("id"):
            merged["id"] = f"device-{i+1}"
        if not merged.get("timezone"):
            merged["timezone"] = site_tz
        devices.append(merged)
    cfg["devices"] = devices or [_deep_merge(DEVICE_DEFAULT, {"timezone": site_tz})]
    if not cfg.get("hrms", {}).get("options", {}).get("timezone"):
        cfg.setdefault("hrms", {}).setdefault("options", {})["timezone"] = site_tz
    return cfg


# ── load / save ─────────────────────────────────────────────────
def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    if CONFIG_FILE.exists():
        try:
            file_cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if _looks_old(file_cfg):
                file_cfg = migrate_old(file_cfg)
            cfg = _deep_merge(cfg, file_cfg)
        except Exception as exc:
            log.error("Failed to parse %s: %s", CONFIG_FILE, exc)

    cfg = _normalize(cfg)
    for slot in _secret_slots(cfg):
        v = slot["c"].get(slot["k"])
        if v:
            slot["c"][slot["k"]] = decrypt_value(v)
    _apply_env(cfg)
    return cfg


def save(cfg: dict, *, encrypt_secrets: bool = True) -> None:
    to_save = copy.deepcopy(cfg)
    _normalize(to_save)
    if encrypt_secrets:
        for slot in _secret_slots(to_save):
            v = slot["c"].get(slot["k"])
            if v and not str(v).startswith("ENC:"):
                slot["c"][slot["k"]] = encrypt_value(v)
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(to_save, indent=2), encoding="utf-8")
    log.info("Config saved to %s", CONFIG_FILE)


def _apply_env(cfg: dict) -> None:
    def _set(path, val):
        cur = cfg
        for p in path[:-1]:
            cur = cur[p]
        if isinstance(cur.get(path[-1]), int):
            try:
                val = int(val)
            except ValueError:
                pass
        cur[path[-1]] = val

    dev0 = cfg["devices"][0]["connection"]
    mapping = {
        "BIOMETRIC_DEVICE_IP": lambda v: dev0.__setitem__("ip", v),
        "BIOMETRIC_DEVICE_PORT": lambda v: dev0.__setitem__("port", int(v)),
        "BIOMETRIC_FRAPPE_URL": lambda v: _set(["hrms", "connection", "url"], v),
        "BIOMETRIC_FRAPPE_API_KEY": lambda v: _set(["hrms", "connection", "api_key"], v),
        "BIOMETRIC_FRAPPE_API_SECRET": lambda v: _set(["hrms", "connection", "api_secret"], v),
        "BIOMETRIC_SYNC_INTERVAL": lambda v: _set(["sync", "attendance", "interval_seconds"], int(v)),
        "BIOMETRIC_WEB_USERNAME": lambda v: _set(["web", "username"], v),
        "BIOMETRIC_WEB_PASSWORD": lambda v: _set(["web", "password"], v),
        "BIOMETRIC_WEB_PORT": lambda v: _set(["web", "port"], int(v)),
    }
    for env, apply in mapping.items():
        val = os.environ.get(env)
        if val is not None:
            try:
                apply(val)
            except Exception as exc:
                log.warning("env %s ignored: %s", env, exc)


# ── validation ──────────────────────────────────────────────────
def validate(cfg: dict) -> list[str]:
    errors: list[str] = []
    devices = cfg.get("devices", [])
    if not devices:
        errors.append("at least one device is required")
    ids = [d.get("id") for d in devices]
    if len(ids) != len(set(ids)):
        errors.append("device ids must be unique")
    for d in devices:
        did = d.get("id", "?")
        if d.get("driver") != "mock" and not d.get("connection", {}).get("ip"):
            errors.append(f"device '{did}': connection.ip is required")
        port = d.get("connection", {}).get("port", 0)
        if not (1 <= int(port or 0) <= 65535):
            errors.append(f"device '{did}': port must be 1–65535")

    hrms = cfg.get("hrms", {}).get("connection", {})
    if not hrms.get("url"):
        errors.append("hrms.connection.url is required")
    if not hrms.get("api_key"):
        errors.append("hrms.connection.api_key is required")
    if not hrms.get("api_secret"):
        errors.append("hrms.connection.api_secret is required")

    web = cfg.get("web", {})
    if web.get("enabled") and not web.get("password"):
        errors.append("web.password is required when the web UI is enabled")
    return errors


# ── helpers ─────────────────────────────────────────────────────
def enabled_devices(cfg: dict) -> list[dict]:
    return [d for d in cfg.get("devices", []) if d.get("enabled", True)]


def get_device(cfg: dict, device_id: str) -> dict | None:
    return next((d for d in cfg.get("devices", []) if d.get("id") == device_id), None)


def flow_enabled(device: dict, flow: str) -> bool:
    return bool(device.get("flows", {}).get(flow, False))
