# Biometric Connector — Infrastructure Plan

> Target: a **configurable, bidirectional** bridge between **many kinds of biometric
> devices** and **an HRMS** (Frappe HR / ERPNext today, others later).
> Approach: **evolve the current MVP in place** — keep the parts that are solid,
> introduce two abstraction seams (device driver, HRMS connector), and grow the
> single-direction pipeline into a bidirectional one.

> **Status (implemented):** Phases 0–6 are built and verified end-to-end in DEV_MODE
> (config + real-DB migration, all five flows, capability-aware web UI). The seams,
> canonical model, multi-device config, unified mapping, orchestrator, and UI are in
> place. Remaining polish: cross-vendor template portability (§9.1), a scheduler upgrade
> (§9.3), and hardening the ZK template/command paths against real hardware. See README
> for usage.

---

## 1. Where we are today

The current code is a working single-purpose MVP: **one ZKTeco device → one ERPNext instance, attendance only.**

### What's solid and worth keeping
- **Durable buffer + retry** — `connector/sync.py` + `connector/database.py`: SQLite (WAL), a
  UNIQUE-constraint dedup, a retry queue with exponential backoff and dead-lettering. This is the
  right backbone; almost everything else hangs off it.
- **Config layering** — `config/manager.py`: defaults → file → env, Fernet-encrypted secrets,
  validation. Good foundation; needs a schema reshape (§4).
- **Operational surface** — Click CLI (`connector/cli.py`), scheduler + signal handling
  (`connector/service.py`), Flask web UI, systemd unit, `DEV_MODE` + device-dump replay for
  offline development. Keep all of it.

### What's broken or duplicated (must resolve before building up)
| Issue | Detail |
|---|---|
| **Two sync engines** | `sync.py` (works: `FrappeClient.post_checkin` → `/api/resource/Employee Checkin`) vs `frappe_sync.py` (the web "Sync to OPTERP" button). The second calls `get_frappe_client()` and `db.get_conn()` — **neither exists** — and expects the `frappe-client` library, **not installed / not in requirements**. It cannot run. |
| **Two Frappe clients** | Custom `FrappeClient` (HTTP, real) vs the `frappeclient`-style object `frappe_sync.py` assumes (`.get_list/.insert/.get/.save`). Different APIs, same job. |
| **Three mapping schemes that disagree** | (a) `attendance_device_id` on the Frappe Employee; (b) local `device_mappings.json` via `device_mapping.py` — full CRUD wired into the UI but **never read by either sync engine**; (c) `setup_device_to_employee_mapping` write-back (broken lib). No single source of truth. |
| **Hardwired both ends** | Device side: `from zk import ZK`, ZK status-byte punch map. HRMS side: Frappe doctypes/fields (`Employee Checkin`, `log_type`, `attendance_device_id`, `skip_auto_attendance`, `offshift`) scattered across two files. |
| **Single device** | `device.ip` is one string; no notion of a fleet. The dedup key already includes `device_ip`, so the DB *can* hold many — but config/orchestration can't. |
| **Security** | `config/secret.key` and the encrypted `config.json` appear committed **together** in the initial commit → the encryption is void, and real ERPNext API creds (`angel.opterp.com`) are effectively exposed. Must rotate + split. |
| **Cruft** | Two virtualenvs committed (`.venv` py3.12, `env` py3.14); `database/biometric.db` committed. |

---

## 2. Target architecture

Five layers, two of them new abstraction seams (marked ★). Everything device-specific lives
below the driver seam; everything HRMS-specific lives below the connector seam; the core speaks
only the **canonical model** (§3).

```
            ┌─────────────────────────────────────────────────────────────┐
            │  Control surface:  CLI  ·  Web UI  ·  REST API  ·  systemd    │
            └───────────────┬──────────────────────────────┬──────────────┘
                            │                              │
                 ┌──────────▼──────────┐        ┌──────────▼──────────────┐
                 │   Orchestrator      │        │   Config + Registry     │
                 │  per-device jobs,   │        │  devices[] , hrms{} ,    │
                 │  scheduling, state  │        │  driver/connector lookup │
                 └──────────┬──────────┘        └─────────────────────────┘
                            │
             ┌──────────────▼───────────────────────────────────┐
             │            Sync engine (canonical model)          │
             │  attendance↑ · provisioning↓ · templates↕ ·       │
             │  commands↓ · corrections↓   + SQLite buffer/retry │
             └───────┬───────────────────────────────────┬───────┘
        ★ Device seam │                                   │ ★ HRMS seam
        ┌─────────────▼─────────────┐        ┌────────────▼──────────────┐
        │  BiometricDriver (ABC)    │        │  HRMSConnector (ABC)       │
        │  + DeviceCapabilities     │        │  + capability flags        │
        ├───────────────────────────┤        ├────────────────────────────┤
        │ zkteco (pyzk)  ← first     │        │ frappe  ← first & only     │
        │ suprema / hikvision / …    │        │ (rest/db/file … later)     │
        │ mock / dump-replay         │        │                            │
        └─────────────┬─────────────┘        └────────────┬───────────────┘
             physical devices (LAN)                   HRMS HTTP API
```

**Why capabilities are the key idea.** "Millions of devices" = enormous heterogeneity. The engine
never assumes a device can do X; it asks the driver `capabilities()` and only schedules flows the
device (and the connector) actually support. A cheap fingerprint reader might be attendance-only;
a modern panel supports templates + door control. Same engine, driven by declared capability.

### 2.1 Device driver seam (`connector/drivers/`)

```python
class DeviceCapabilities:
    attendance:  bool   # fetch_attendance / clear_attendance
    users:       bool   # list/upsert/delete users  (provisioning ↓)
    templates:   bool   # fingerprint/face/card template get/set  (templates ↕)
    commands:    set[str]  # {"restart","set_time","clear_attendance","open_door","live_capture",...}

class BiometricDriver(ABC):
    # identity
    def capabilities(self) -> DeviceCapabilities: ...
    def test_connection(self) -> ConnResult: ...
    def device_info(self) -> DeviceInfo: ...            # serial, firmware, user count

    # attendance   (device → HRMS)
    def fetch_attendance(self, since: datetime | None = None) -> list[PunchEvent]: ...
    def clear_attendance(self) -> None: ...             # only after confirmed sync

    # users / provisioning   (HRMS → device)
    def list_users(self) -> list[DeviceUser]: ...
    def upsert_user(self, user: DeviceUser) -> None: ...
    def delete_user(self, uid: str) -> None: ...

    # biometric templates   (↕)
    def get_templates(self, uid: str) -> list[BioTemplate]: ...
    def set_templates(self, uid: str, templates: list[BioTemplate]) -> None: ...

    # commands / control   (↓)
    def execute(self, cmd: DeviceCommand) -> CommandResult: ...
```

- `ZKTecoDriver` wraps today's `connector/device.py` logic (pyzk) and implements **all** of the
  above — pyzk covers attendance, users, templates, restart/set-time/door/live-capture. It is the
  reference driver that proves the interface.
- `MockDriver` / dump-replay: today's `mock_device.py` + `device_dump.py` become a driver, so
  `DEV_MODE` and offline replay keep working with zero special-casing in the engine.
- New vendors = one new file + a registry entry. No engine changes.
- **Registry**: `drivers/__init__.py` maps `"zkteco" → ZKTecoDriver`; config's
  `device.driver` selects it. Later this can be an entry-point plugin system for out-of-tree drivers.

### 2.2 HRMS connector seam (`connector/connectors/`)

```python
class HRMSConnector(ABC):
    def test_connection(self) -> ConnResult: ...

    # attendance sink   (device → HRMS)
    def push_checkin(self, e: CanonicalCheckin) -> PushResult: ...
    def push_checkins_bulk(self, es: list[CanonicalCheckin]) -> list[PushResult]: ...

    # employee source   (HRMS → device provisioning)
    def list_employees(self, changed_since: datetime | None = None) -> list[CanonicalEmployee]: ...
    def resolve_employee(self, device_id: str, device_uid: str) -> str | None: ...

    # corrections   (HRMS → device)
    def list_checkin_changes(self, since: datetime) -> list[CheckinChange]: ...
```

- `FrappeConnector` = the **one** real client: fold `FrappeClient` + the useful bits of
  `frappe_sync.py` into it; delete the broken duplicate. All Frappe field/doctype names become
  **config options** on the connector (`checkin_doctype`, `device_id_field`,
  `skip_auto_attendance`, …) so an ERPNext customization doesn't require code edits.
- Connectors also declare capabilities (e.g. a write-only CSV drop can't `list_employees`), so the
  engine skips reverse flows a backend can't support — same pattern as devices.

### 2.3 Orchestrator

Given the confirmed scale (many models, **handful-to-dozens of devices per site, single service**),
no broker/agents are needed. The orchestrator:
- Loads the device registry from config, instantiates one driver per enabled device.
- Runs per-device, per-flow jobs on a small thread pool (each device owns its own connection
  lifecycle; devices are independent so one offline device never blocks others).
- Tracks per-device state (last attendance cursor, last provisioning hash, last seen) in the DB.
- Replaces the single global `schedule.every(interval)` with per-flow intervals (attendance every
  ~60s; provisioning/templates every ~hour; commands on demand).

---

## 3. Canonical model (`connector/models.py`)

The lingua franca between the two seams — no ZK bytes, no Frappe field names.

| Type | Fields (essentials) |
|---|---|
| `CanonicalEmployee` | `ext_id` (HRMS PK), `code`, `name`, `active`, `department`, `device_uids` (per-device enrollment), `template_refs` |
| `PunchEvent` | `device_id`, `device_uid`, `timestamp` (UTC, tz-aware), `direction` (IN/OUT/UNKNOWN), `raw` (original payload) |
| `CanonicalCheckin` | resolved `employee_ext_id` + `PunchEvent` + provenance |
| `DeviceUser` | `uid`, `name`, `privilege`, `card`, `password`, `template_refs` |
| `BioTemplate` | `kind` (fp/face/palm/card), `finger_index`, `data` (bytes/b64), `algo_version` |
| `Mapping` | `(device_id, device_uid) ↔ employee_ext_id`, `source`, `updated_at` |
| `DeviceCommand` / `CommandResult` | `type`, `payload`, `status`, `result` |
| `CheckinChange` | `employee_ext_id`, `time`, `op` (edit/delete) |

**Time**: fix the current bug where naive device timestamps are stamped as UTC
(`device.py` treats device-local as UTC). Add per-device `timezone` config and convert to real UTC
on ingest.

---

## 4. Config redesign

From flat single-device to a **device fleet + one HRMS backend**, backward-compatible via a
one-time migration (wrap the old `device{}` block into `devices[0]`).

```jsonc
{
  "site": { "name": "HQ", "timezone": "Asia/Kathmandu" },

  "devices": [
    {
      "id": "gate-1",                 // stable logical id (replaces device_ip as the key)
      "driver": "zkteco",
      "enabled": true,
      "connection": { "ip": "192.168.1.190", "port": 4370, "timeout": 10, "retries": 3 },
      "timezone": "Asia/Kathmandu",
      "flows": { "attendance": true, "provisioning": false, "templates": false },
      "capabilities_override": {}     // rarely: force-disable a flaky capability
    }
  ],

  "hrms": {
    "backend": "frappe",
    "connection": { "url": "", "api_key": "ENC:…", "api_secret": "ENC:…" },
    "options": {
      "checkin_doctype": "Employee Checkin",
      "device_id_field": "attendance_device_id",
      "skip_auto_attendance": 1,
      "dedup_window_seconds": 60
    }
  },

  "sync": {
    "attendance":   { "interval_seconds": 60,   "clear_device_after_sync": false },
    "provisioning": { "interval_seconds": 3600, "direction": "hrms_to_device" },
    "templates":    { "interval_seconds": 3600, "central_store": true },
    "corrections":  { "interval_seconds": 3600, "enabled": false }
  },

  "web": { "...": "unchanged" },
  "logging": { "...": "unchanged" }
}
```

Env-override and validation logic in `config/manager.py` extend naturally (validate each device in
the list; secrets stay Fernet-encrypted).

---

## 5. Database schema evolution

Additive migrations (the existing migration runner in `database.py` handles this; bump
`SCHEMA_VERSION`).

- **`attendances`** — replace `device_ip` with `device_id` (logical); keep dedup key
  `(device_id, device_uid, punch_time)`. Add `direction` alias for `punch_type`.
- **`devices`** — registry mirror + state: `id, driver, last_attendance_at, last_seen_at,
  last_provision_hash, status`.
- **`mappings`** — the single source of truth: `device_id, device_uid, employee_ext_id, source
  (hrms|manual|auto), updated_at`. Kills `device_mappings.json` and the "which scheme wins?"
  ambiguity.
- **`enrolled_users`** — provisioning diff state per device: `device_id, device_uid,
  employee_ext_id, name_hash, template_hash, synced_at` → lets the reverse flow push only changes.
- **`templates`** (central store, optional) — `employee_ext_id, kind, finger_index, data, hash,
  algo_version` → "enroll once, works on every device the person is assigned to."
- **`command_queue`** — control/provisioning tasks: `device_id, type, payload, status, attempts,
  next_attempt, result` → same durable-retry pattern as attendance, reused for the down direction.
- **`sync_runs`** — add `job_type` (attendance/provisioning/templates/commands/corrections) and
  `device_id`.

---

## 6. The five flows

| # | Flow | Direction | Mechanism |
|---|---|---|---|
| 1 | **Attendance** | device → HRMS | Existing pipeline, generalized: driver `fetch_attendance` → dedup/buffer in SQLite → connector `push_checkin` → mark synced / retry / dead-letter. |
| 2 | **Provisioning** | HRMS → device | Connector `list_employees(changed_since)` → diff against `enrolled_users` → enqueue `upsert_user`/`delete_user` per assigned device → drain via `command_queue`. Also writes `attendance_device_id` back so mapping stays consistent. |
| 3 | **Templates** | ↕ (via central store) | Capture from an enrolling device → store in `templates` → distribute to the person's other assigned devices via `set_templates`. Enroll-once model. |
| 4 | **Commands** | control → device | UI/API/schedule enqueues `DeviceCommand` (restart, set_time, clear, open_door, live_capture) → orchestrator executes via driver → result recorded. |
| 5 | **Corrections** | HRMS → device/local | Connector `list_checkin_changes(since)` → reconcile local buffer and, where meaningful, device state. Lowest priority; off by default. |

Mapping is resolved once, centrally: **local `mappings` table → HRMS `resolve_employee` (cached)
→ unmapped queue** surfaced in the UI. Both directions read/write the same table.

---

## 7. Module layout after evolution

```
connector/
  models.py              ← NEW canonical types + capabilities
  drivers/
    __init__.py          ← registry: name → driver class
    base.py              ← BiometricDriver ABC, DeviceCapabilities
    zkteco.py            ← from today's device.py (pyzk)
    mock.py              ← from today's mock_device.py + device_dump.py
  connectors/
    __init__.py          ← registry: name → connector class
    base.py              ← HRMSConnector ABC
    frappe.py            ← FrappeClient + frappe_sync.py merged; field names → config
  engine/
    attendance.py        ← today's sync.py, generalized to (driver, connector)
    provisioning.py      ← NEW  (flow 2)
    templates.py         ← NEW  (flow 3)
    commands.py          ← NEW  (flow 4)
    corrections.py       ← NEW  (flow 5)
  mapping.py             ← unified resolver (replaces device_mapping.py + scattered lookups)
  database.py            ← extended schema + helpers
  orchestrator.py        ← from today's service.py, per-device/per-flow
  web/ , cli.py , logger.py , security.py   ← extended, not replaced
```

`device.py`, `sync.py`, `frappe_client.py`, `frappe_sync.py`, `device_mapping.py`,
`mock_device.py` are **absorbed**, not left as parallel copies.

---

## 8. Phased roadmap (each phase independently shippable)

| Phase | Goal | Risk | Ships |
|---|---|---|---|
| **0 — Consolidate & secure** | Delete the broken `frappe_sync`/`get_frappe_client`/`get_conn` path; one Frappe client; one mapping resolver reading the DB; rotate + split committed secrets; `.gitignore` key/db/venvs; single requirements. | Low | A coherent, honest single-device MVP with no dead code. |
| **1 — Seams (no behavior change)** | Extract `BiometricDriver`+`ZKTecoDriver`, `HRMSConnector`+`FrappeConnector`, `models.py`, registries. Wire the existing attendance flow through them. Mock becomes a driver. | Med | Same features, now pluggable. Interface validated by a real driver + connector. |
| **2 — Multi-device** | `devices[]` config + migration, `devices`/state tables, per-device orchestration, dedup by `device_id`, per-device UI. | Med | Fleet of devices per site. |
| **3 — Mapping unification** | DB-backed `mappings`, unmapped queue + UI, write `attendance_device_id` back. | Low | One trustworthy mapping story. |
| **4 — Provisioning ↓** | `list_employees` + diff engine + `command_queue` + `upsert/delete_user`. | Med | HRMS employees auto-enrolled onto devices. |
| **5 — Templates ↕** | Central `templates` store, capture + distribute across assigned devices. | High | Enroll-once biometrics. |
| **6 — Commands ↓** | Queue-driven control ops + UI (restart/time/clear/door/live). | Med | Remote device control. |
| **7 — Corrections ↓** | Reflect HRMS checkin edits/deletes. | Med | Off by default; opt-in. |

Phases 0–3 make the system *correct and general*; 4–7 deliver the bidirectional scope you asked
for, hardest-value-last, each gated behind a capability + config flag.

---

## 9. Decisions still open (not blocking Phase 0–1)

1. **Template portability across vendors** — ZK templates aren't universally interchangeable with
   other vendors' algorithms. The central store may need to key templates by `(algo_version)` and
   only distribute to compatible devices. Revisit at Phase 5.
2. **Secret storage** — stay with Fernet-file, or move to OS keyring / env-injected secrets for
   the split in Phase 0? (Recommend: file for now, but key **outside** the repo tree.)
3. **Scheduler** — keep `schedule` (simple) or move to APScheduler (per-job intervals, jitter,
   missed-run policy)? Recommend APScheduler at Phase 2 when per-flow timing arrives.
4. **Web API shape** — the current template-rendered Flask UI vs a JSON API + richer frontend as
   device/flow count grows. Defer.
```
