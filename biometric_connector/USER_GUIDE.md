# Biometric Connector — Site Operator Guide

A short, non-technical guide for the person running the connector at a site (HR admin /
office manager). For architecture and developer docs see `README.md` and
`INFRASTRUCTURE_PLAN.md`. This same guide is available inside the app under **Help**.

---

## What it does

The connector reads **attendance punches** from your biometric device(s) and files them
in your HR system as check-ins — automatically, on a schedule. It can also push
**employees onto devices** and run device commands (restart, sync clock, open door…).

You set it up once, tell it **which device user is which employee**, and let it run.

> Every punch is saved locally first, then sent to the HR system. If the network or HR
> system is down, nothing is lost — it retries until it succeeds.

---

## Logging in

Open `http://<server-ip>:5000` in a browser and sign in with the username and password
set during setup. (Change a weak password under **Settings**.)

---

## First-time setup (4 steps)

1. **Check devices are reachable.** On the **Fleet** page each device has a status dot —
   green = reachable. Click **Test** to check now.
2. **Check employees exist in HR.** Open **Employees** — it lists everyone in your HR
   system and whether each already has a *Device UID*. People without one show *unmapped*.
3. **Map device users to employees.** Open **Mapping**. The *Unmapped device users* list
   shows every ID seen on a device that isn’t linked yet. For each, pick the employee from
   the dropdown and click **Save**. If the device reports a name, a likely match is
   pre-selected.
4. **Let it sync.** Once mapped, punches sync on their own. Click **Sync** on Fleet to run
   immediately, then check **Attendance** for records marked *synced*.

---

## Mapping — the important part

A device knows people only by a number (a **Device UID**, e.g. `7`). Your HR system knows
them by name and an employee ID. **Mapping** links the two.

- **One-by-one** — on **Mapping**, use each unmapped row: choose the employee, click **Save**.
- **Already set in HR?** Click **Pull from HRMS** to import all device ids already stored on
  employee records at once.
- **Write it back** — tick *write id back to HRMS* before saving to also store the device id
  on the employee’s HR record.
- **Bulk** — paste a CSV (`device_id,device_uid,employee_ext_id`) into the import box.

Tip: use `*` as the device to map a UID across **all** devices.

---

## Reading the dashboard

| Tile / element | Meaning |
|---|---|
| **Total / Synced / Pending / Dead-letter** | punches total, sent OK, waiting, and failed-too-many-times |
| **Device card** | status, which flows are on, and what the device supports |
| **Recent activity** | the last sync runs and whether they succeeded |

Controls a device can’t perform are hidden automatically.

---

## Other tasks

- **Provisioning** — push HR employees onto a device as device users (no manual enrolment).
- **Commands** — restart, sync clock, clear log, open door… only supported commands appear.
- **Settings** — HR connection, sync timing, web login. Adding/removing devices is done in
  `config.json` or `python run.py config set`.

---

## Troubleshooting

| Symptom | What to do |
|---|---|
| Device dot red / “unreachable” | Check power + network; verify IP/port in Settings; click **Test**. |
| Punches stuck “pending” | Usually the HR connection — use **Test HRMS**; check URL + API key. |
| A person’s punches never arrive | They’re probably **unmapped** — assign them on the Mapping page. |
| “Dead-letter” | A punch failed 5+ times; fix the cause (mapping/HR), new syncs retry it. |
| Still stuck | Open **Logs** — recent errors are shown in red. |

---

## Glossary

- **Device UID** — the number a device uses for a person.
- **Mapping** — the link between a Device UID and an employee.
- **Flow** — a sync direction: attendance (device→HR), provisioning (HR→device), templates, commands.
- **Capability** — something a device can do; the app only offers supported actions.
- **Sync** — sending punches to the HR system.
