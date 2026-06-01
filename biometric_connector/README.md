# Biometric Connector

Syncs attendance from a **ZK/ZKTeco biometric device** to **ERPNext Employee Checkin** records.

---

## Features

| Feature | Detail |
|---|---|
| Device connection | Retry with configurable backoff |
| Deduplication | UNIQUE constraint — never double-posts |
| Retry queue | Exponential back-off, dead-letter after 5 failures |
| Encrypted secrets | Fernet-encrypted API keys on disk |
| Web UI | Dashboard, config editor, live log viewer |
| CLI | `setup`, `sync`, `status`, `test`, `config set` |
| Systemd ready | Drop-in service file included |

---

## Quick Start

```bash
# 1. Clone / copy to server
cd /opt && git clone <repo> biometric_connector && cd biometric_connector

# 2. Create virtualenv and install
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 3. First-run wizard (sets secrets, generates encryption key)
python run.py setup

# 4. Start
python run.py start
```

The web UI will be at **http://SERVER_IP:5000** (default credentials set in `setup`).

---

## Running as a System Service

```bash
# Copy and enable the service
sudo cp biometric-connector.service /etc/systemd/system/
sudo useradd -r -s /sbin/nologin biometric
sudo chown -R biometric:biometric /opt/biometric_connector
sudo systemctl daemon-reload
sudo systemctl enable --now biometric-connector

# Check status
sudo systemctl status biometric-connector
sudo journalctl -u biometric-connector -f
```

---

## CLI Reference

```
python run.py setup            # First-run wizard
python run.py start            # Start service (daemon + web UI)
python run.py sync             # One-shot sync, print JSON summary
python run.py status           # Print DB stats
python run.py test             # Test device + Frappe connectivity
python run.py config show      # Show config (secrets masked)
python run.py config set device.ip 192.168.1.200
python run.py config set sync.interval_seconds 30
```

---

## Environment Variable Overrides

Any config value can be overridden without touching the config file:

| Variable | Config path |
|---|---|
| `BIOMETRIC_DEVICE_IP` | `device.ip` |
| `BIOMETRIC_DEVICE_PORT` | `device.port` |
| `BIOMETRIC_FRAPPE_URL` | `frappe.url` |
| `BIOMETRIC_FRAPPE_API_KEY` | `frappe.api_key` |
| `BIOMETRIC_FRAPPE_API_SECRET` | `frappe.api_secret` |
| `BIOMETRIC_WEB_PASSWORD` | `web.password` |
| `BIOMETRIC_SYNC_INTERVAL` | `sync.interval_seconds` |

---

## File Layout

```
biometric_connector/
├── run.py                     # Entry point
├── requirements.txt
├── biometric-connector.service
├── config/
│   ├── config.json            # Encrypted config (do NOT commit)
│   ├── secret.key             # Encryption key  (do NOT commit)
│   └── manager.py             # Config load/save/encrypt/validate
├── connector/
│   ├── cli.py                 # Click CLI
│   ├── database.py            # SQLite + WAL + migrations
│   ├── device.py              # ZK device connection
│   ├── frappe_client.py       # ERPNext HTTP client
│   ├── logger.py              # Rotating log setup
│   ├── security.py            # HMAC signing, secret generation
│   ├── service.py             # Scheduler + signal handling
│   ├── sync.py                # Core sync engine
│   └── web.py                 # Flask web UI
├── database/
│   └── biometric.db           # SQLite DB
└── logs/
    ├── connector.log
    └── sync.log
```

---

## Web UI

| Path | Description |
|---|---|
| `/` | Dashboard — stats + quick actions |
| `/config` | Edit all settings (password protected) |
| `/logs` | Live rotating log viewer |

---

## Security Notes

- `config/secret.key` must be **chmod 600** and excluded from version control.
- The web UI uses session-based auth; set a strong password in `setup`.
- API keys are stored Fernet-encrypted; only the local key file can decrypt them.
- The systemd unit runs as an unprivileged `biometric` user.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `pyzk not installed` | `pip install pyzk` |
| Device timeout | Check IP, port 4370 reachable, device not busy |
| `No employee mapping` | Set `attendance_device_id` on the ERPNext Employee record |
| Frappe 401 | Regenerate API key/secret in ERPNext and re-run `setup` |
| Records stuck pending | Check `sync.log` — may be dead-lettered after 5 failures |
