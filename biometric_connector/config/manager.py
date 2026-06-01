"""
config/manager.py — Load, validate, and optionally encrypt config.

Priority (highest → lowest):
  1. Environment variables  (BIOMETRIC_*)
  2. config.json (plaintext or encrypted)
  3. Compiled defaults

Secrets (frappe.api_key / api_secret) are stored encrypted on disk
using Fernet symmetric encryption.  The encryption key lives in
config/secret.key  (Linux: chmod 600 — never commit this file).

On first run, call `python run.py setup` which will generate
the key and encrypt any secrets already in config.json.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import stat
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR    = Path(__file__).resolve().parent.parent
CONFIG_DIR  = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "config.json"
KEY_FILE    = CONFIG_DIR / "secret.key"

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
DEFAULTS: dict[str, Any] = {
    "device": {
        "ip": "192.168.1.190",
        "port": 4370,
        "timeout": 10,
        "retries": 3,
        "retry_delay": 5,
    },
    "frappe": {
        "url": "",
        "api_key": "",
        "api_secret": "",
        "timeout": 30,
        "max_retries": 5,
        "backoff_factor": 2,
    },
    "sync": {
        "interval_seconds": 60,
        "batch_size": 200,
        "lookback_hours": 24,
    },
    "web": {
        "enabled": True,
        "host": "0.0.0.0",
        "port": 5000,
        "username": "admin",
        "password": "",
        "secret_key": "",
    },
    "logging": {
        "level": "INFO",
        "max_bytes": 5242880,
        "backup_count": 5,
    },
    "platform": {
        # Auto-detected at runtime; can be overridden in config.json
        "autostart": False,           # register as Windows Task / systemd service
        "windows_task_name": "BiometricConnector",
    },
}

# ---------------------------------------------------------------------------
# Encryption helpers
# ---------------------------------------------------------------------------
ENCRYPTED_FIELDS = [
    ("frappe", "api_key"),
    ("frappe", "api_secret"),
    ("web", "password"),
    ("web", "secret_key"),
]


def _get_fernet():
    """Return a Fernet instance, generating the key on first use."""
    from cryptography.fernet import Fernet

    if not KEY_FILE.exists():
        key = Fernet.generate_key()
        KEY_FILE.write_bytes(key)
        _secure_key_file(KEY_FILE)
        log.info("Generated new encryption key at %s", KEY_FILE)
    return Fernet(KEY_FILE.read_bytes())


def _secure_key_file(path: Path) -> None:
    """Restrict key file permissions — best-effort on Windows."""
    if _IS_WINDOWS:
        try:
            import subprocess
            # Remove inherited permissions, grant only current user
            subprocess.run(
                ["icacls", str(path), "/inheritance:r",
                 "/grant:r", f"{os.environ.get('USERNAME','User')}:(R)"],
                check=False, capture_output=True,
            )
        except Exception as exc:
            log.warning("Could not restrict key file permissions on Windows: %s", exc)
    else:
        try:
            path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except Exception as exc:
            log.warning("Could not chmod key file: %s", exc)


def encrypt_value(plaintext: str) -> str:
    f = _get_fernet()
    ct = f.encrypt(plaintext.encode()).decode()
    return f"ENC:{ct}"


def decrypt_value(value: str) -> str:
    if not value.startswith("ENC:"):
        return value
    f = _get_fernet()
    return f.decrypt(value[4:].encode()).decode()


# ---------------------------------------------------------------------------
# Deep merge
# ---------------------------------------------------------------------------
def _deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for k, v in override.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


# ---------------------------------------------------------------------------
# Load / save
# ---------------------------------------------------------------------------
def load() -> dict:
    """Return the merged config dict with secrets decrypted."""
    cfg = _deep_merge({}, DEFAULTS)

    if CONFIG_FILE.exists():
        try:
            file_cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            cfg = _deep_merge(cfg, file_cfg)
        except Exception as exc:
            log.error("Failed to parse %s: %s", CONFIG_FILE, exc)

    for section, key in ENCRYPTED_FIELDS:
        val = cfg.get(section, {}).get(key, "")
        if val:
            cfg[section][key] = decrypt_value(val)

    _apply_env(cfg)
    return cfg


def save(cfg: dict, *, encrypt_secrets: bool = True) -> None:
    """Persist config to disk, optionally encrypting secrets."""
    to_save = json.loads(json.dumps(cfg))

    if encrypt_secrets:
        for section, key in ENCRYPTED_FIELDS:
            val = to_save.get(section, {}).get(key, "")
            if val and not val.startswith("ENC:"):
                to_save[section][key] = encrypt_value(val)

    CONFIG_FILE.write_text(json.dumps(to_save, indent=2), encoding="utf-8")
    log.info("Config saved to %s", CONFIG_FILE)


def _apply_env(cfg: dict) -> None:
    mapping = {
        "BIOMETRIC_DEVICE_IP":        ("device", "ip"),
        "BIOMETRIC_DEVICE_PORT":       ("device", "port"),
        "BIOMETRIC_DEVICE_TIMEOUT":    ("device", "timeout"),
        "BIOMETRIC_FRAPPE_URL":        ("frappe", "url"),
        "BIOMETRIC_FRAPPE_API_KEY":    ("frappe", "api_key"),
        "BIOMETRIC_FRAPPE_API_SECRET": ("frappe", "api_secret"),
        "BIOMETRIC_SYNC_INTERVAL":     ("sync",   "interval_seconds"),
        "BIOMETRIC_WEB_USERNAME":      ("web",    "username"),
        "BIOMETRIC_WEB_PASSWORD":      ("web",    "password"),
        "BIOMETRIC_WEB_SECRET_KEY":    ("web",    "secret_key"),
        "BIOMETRIC_WEB_PORT":          ("web",    "port"),
    }
    for env_var, (section, key) in mapping.items():
        val = os.environ.get(env_var)
        if val is not None:
            existing = cfg.get(section, {}).get(key)
            if isinstance(existing, int):
                val = int(val)
            cfg.setdefault(section, {})[key] = val


def validate(cfg: dict) -> list[str]:
    errors: list[str] = []
    if not cfg.get("device", {}).get("ip"):
        errors.append("device.ip is required")
    port = cfg.get("device", {}).get("port", 0)
    if not (1 <= int(port) <= 65535):
        errors.append(f"device.port must be 1–65535, got {port}")
    frappe = cfg.get("frappe", {})
    if not frappe.get("url"):
        errors.append("frappe.url is required")
    if not frappe.get("api_key"):
        errors.append("frappe.api_key is required")
    if not frappe.get("api_secret"):
        errors.append("frappe.api_secret is required")
    web = cfg.get("web", {})
    if web.get("enabled") and not web.get("password"):
        errors.append("web.password is required when web UI is enabled")
    return errors
