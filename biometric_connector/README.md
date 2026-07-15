# Biometric Connector

A **configurable, bidirectional** bridge between biometric devices and an HRMS.

- **Devices are pluggable** — a driver seam (`connector/drivers/`) means any vendor is a
  new file + registry entry. Ships with `zkteco` (pyzk, UDP/TCP), `hikvision` (ISAPI/HTTP),
  and `mock` (offline/dump replay).
- **HRMS is pluggable** — a connector seam (`connector/connectors/`). Ships with `frappe`
  (Frappe HR / ERPNext). All Frappe field/doctype names are config, not code.
- **Bidirectional** — attendance up; user provisioning, biometric templates, device
  commands, and corrections down. Each flow is gated by the device's declared
  **capabilities**, so heterogeneous fleets just work.
- **Multi-device** — a fleet of devices per site, one service, per-device/per-flow scheduling.

> Architecture & roadmap: see [INFRASTRUCTURE_PLAN.md](INFRASTRUCTURE_PLAN.md).

---

## Architecture

```
   CLI · Web UI · REST API            ← control surface
            │
      Orchestrator  ──────────────────← per-device / per-flow scheduling + command drain
            │
      Sync engine (canonical model)   ← attendance / provisioning / templates / commands / corrections
       │                     │
  ★ BiometricDriver     ★ HRMSConnector
   zkteco · mock          frappe
       │                     │
   devices (LAN)         HRMS HTTP API
```

The engine speaks only the **canonical model** (`connector/models.py`). Everything
device-specific lives below the driver seam; everything HRMS-specific below the connector
seam. Each driver/connector advertises `capabilities()`, and the engine only runs flows a
device actually supports.

### Module layout
```
connector/
  models.py            canonical types + capabilities
  drivers/             device seam:  base · zkteco · mock · registry
  connectors/          HRMS seam:    base · frappe · registry
  engine/              flows: attendance · provisioning · templates · commands · corrections
  mapping.py           single source of truth for device-uid → employee
  database.py          SQLite (WAL) buffer, retry queue, device/mapping/command/template state
  orchestrator.py      the service loop
  web/                 Flask app factory, routes, capability-aware API
  cli.py               Click CLI
config/manager.py      fleet config: devices[] + hrms{} + per-flow sync (auto-migrates old configs)
```

---

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python run.py setup       # wizard: site tz, first device, HRMS creds, web login
python run.py start        # orchestrator + web UI on http://SERVER_IP:5000
```

### Develop with no hardware
```bash
python run.py dump                 # capture real device data (once, if you have a device)
DEV_MODE=true python run.py start  # every device is served by the mock/dump driver
```

---

## CLI

```
python run.py setup                       first-run wizard
python run.py start                       run orchestrator + web UI
python run.py sync --flow attendance      run one flow once (attendance|provisioning|templates|commands|corrections)
python run.py sync --device gate-1        limit to one device
python run.py status                      DB stats + device state
python run.py test [--device ID]          device + HRMS connectivity
python run.py reset-password              reset the web UI login (secure prompt)
python run.py devices                     list configured devices
python run.py drivers                     list available drivers / HRMS backends
python run.py dump [--name X] [--list]    capture device data for offline replay
python run.py config show
python run.py config set hrms.connection.url https://site.example.com
python run.py config set devices.0.connection.ip 192.168.1.200
```

---

## Web UI

| Path | Description |
|---|---|
| `/` | Fleet dashboard — KPIs, device cards (status + capabilities + flow state), recent runs |
| `/devices/<id>` | Device detail — info, capabilities, live users, control commands, runs |
| `/mapping` | Device-uid ↔ employee mapping: unmapped queue, HRMS pull, CSV import/export |
| `/provisioning` | Push HRMS employees onto devices |
| `/commands` | Capability-gated command console + durable queue |
| `/entries` | Attendance records |
| `/logs` | Live log viewer |
| `/config` | Settings |

The UI is theme-aware (light/dark) and disables controls a device can't perform.

---

## Configuration shape

```jsonc
{
  "site":   { "name": "HQ", "timezone": "Asia/Kathmandu" },
  "devices": [
    { "id": "gate-1", "driver": "zkteco", "enabled": true,
      "connection": { "ip": "192.168.1.190", "port": 4370 },
      "timezone": "Asia/Kathmandu",
      "flows": { "attendance": true, "provisioning": false, "templates": false } }
  ],
  "hrms": {
    "backend": "frappe",
    "connection": { "url": "", "api_key": "ENC:…", "api_secret": "ENC:…" },
    "options": { "checkin_doctype": "Employee Checkin", "device_id_field": "attendance_device_id" }
  },
  "sync": {
    "attendance":   { "interval_seconds": 60,   "clear_device_after_sync": false },
    "provisioning": { "interval_seconds": 3600, "delete_stale": false },
    "templates":    { "interval_seconds": 3600 },
    "commands":     { "poll_seconds": 15 }
  }
}
```

Secrets (HRMS keys, web password, device passwords) are Fernet-encrypted on disk;
`config/secret.key` is git-ignored and chmod 600. Legacy `device{}`/`frappe{}` configs and
old databases are migrated automatically on first load.

---

## Run as a service

```bash
sudo cp biometric-connector.service /etc/systemd/system/
sudo systemctl enable --now biometric-connector
sudo journalctl -u biometric-connector -f
```
