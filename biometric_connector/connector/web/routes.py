"""
connector/web/routes.py — pages + JSON API for the connector.

Routes reload config fresh so UI edits take effect immediately, and expose device/
connector *capabilities* so the frontend can disable controls a device can't perform.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from flask import jsonify, redirect, render_template, request, session, url_for, flash

from config import manager as cfg_mgr
from connector import database as db
from connector import mapping
from connector.connectors import available_connectors, build_connector
from connector.drivers import available_drivers, build_driver
from connector.engine import attendance, commands as cmd_engine, provisioning, templates
from connector.web.auth import login_required
from connector.web.helpers import tail

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = BASE_DIR / "logs"


def _dev_mode() -> bool:
    return os.environ.get("DEV_MODE", "").lower() in ("true", "1", "yes")


def _device_view(cfg: dict, d: dict, state: dict | None) -> dict:
    """Merge configured device + DB state + (offline) capabilities for the UI."""
    try:
        caps = build_driver(d).capabilities().to_dict()
    except Exception as exc:
        caps = {"features": [], "commands": [], "error": str(exc)}
    return {
        "id": d["id"], "driver": d.get("driver"), "enabled": d.get("enabled", True),
        "ip": d.get("connection", {}).get("ip", ""), "timezone": d.get("timezone", ""),
        "flows": d.get("flows", {}), "capabilities": caps,
        "status": (state or {}).get("status", "unknown"),
        "last_seen_at": (state or {}).get("last_seen_at"),
        "last_attendance_at": (state or {}).get("last_attendance_at"),
        "last_error": (state or {}).get("last_error"),
    }


def _driver_names() -> list[str]:
    return [d["name"] for d in available_drivers()]


_EMP_CACHE = {"at": 0.0, "names": {}}

def _employee_names() -> dict:
    """{ext_id: employee_name} from the HRMS, cached ~5 min. Best-effort — never raises."""
    if _EMP_CACHE["names"] and (time.time() - _EMP_CACHE["at"] < 300):
        return _EMP_CACHE["names"]
    try:
        emps = build_connector(cfg_mgr.load()["hrms"]).list_employees()
        _EMP_CACHE["names"] = {e.ext_id: e.name for e in emps}
        _EMP_CACHE["at"] = time.time()
    except Exception as exc:
        log.warning("employee name cache refresh failed: %s", exc)
    return _EMP_CACHE["names"]


def _device_from_payload(d: dict, existing: dict | None) -> dict:
    """Build a normalized device config dict from an API payload."""
    base = dict(existing) if existing else {
        "id": "", "driver": "zkteco", "enabled": True,
        "connection": {"ip": "", "port": 4370, "timeout": 10, "retries": 3, "retry_delay": 5, "password": ""},
        "timezone": "", "flows": {"attendance": True, "provisioning": False, "templates": False}, "options": {},
    }
    conn = dict(base.get("connection", {}))
    inc = d.get("connection", {}) or {}
    if "ip" in inc: conn["ip"] = str(inc["ip"]).strip()
    if inc.get("port"): conn["port"] = int(inc["port"])
    if inc.get("timeout"): conn["timeout"] = int(inc["timeout"])
    if inc.get("retries"): conn["retries"] = int(inc["retries"])
    if "username" in inc: conn["username"] = str(inc["username"]).strip()
    # password: only overwrite when a real new value is given (not blank / mask)
    pw = inc.get("password")
    if pw and "•" not in pw and pw != "********":
        conn["password"] = pw
    if d.get("clear_password"):
        conn["password"] = ""   # explicit clear (blank field alone means "keep")

    flows = dict(base.get("flows", {}))
    for k in ("attendance", "provisioning", "templates"):
        if k in (d.get("flows") or {}):
            flows[k] = bool(d["flows"][k])

    return {
        "id": (d.get("id") or base.get("id") or "").strip(),
        "driver": d.get("driver", base.get("driver", "zkteco")),
        "enabled": bool(d.get("enabled", base.get("enabled", True))),
        "connection": conn,
        "timezone": (d.get("timezone", base.get("timezone", "")) or "").strip(),
        "flows": flows,
        "options": base.get("options", {}),
    }


def _validate_device(dev: dict) -> list[str]:
    import re
    errs = []
    if not dev["id"] or not re.match(r"^[A-Za-z0-9._-]{1,40}$", dev["id"]):
        errs.append("id must be 1–40 chars: letters, digits, . _ -")
    if dev["driver"] not in _driver_names():
        errs.append(f"unknown driver '{dev['driver']}'")
    port = dev["connection"].get("port", 0)
    if not (1 <= int(port or 0) <= 65535):
        errs.append("port must be 1–65535")
    if dev["driver"] != "mock" and not dev["connection"].get("ip"):
        errs.append("IP address is required")
    return errs


def _run_flow_async(flow: str, device_id: str | None):
    cfg = cfg_mgr.load()

    def _do():
        try:
            conn = build_connector(cfg["hrms"])
            if flow == "commands":
                cmd_engine.drain(cfg); return
            devices = [cfg_mgr.get_device(cfg, device_id)] if device_id else cfg_mgr.enabled_devices(cfg)
            runner = {"attendance": attendance.run, "provisioning": provisioning.run,
                      "templates": templates.run}.get(flow)
            for d in filter(None, devices):
                runner(build_driver(d), conn, cfg)
        except Exception as exc:
            log.exception("async flow %s failed: %s", flow, exc)

    threading.Thread(target=_do, daemon=True, name=f"flow-{flow}").start()


def register_routes(app, cfg: dict):

    @app.context_processor
    def _globals():
        try:
            site = cfg_mgr.load().get("site", {})
        except Exception:
            site = {}
        return {"g_site": site, "g_dev_mode": _dev_mode()}

    # ── auth ────────────────────────────────────────────────────
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            c = cfg_mgr.load()
            if (request.form.get("username") == c["web"]["username"]
                    and request.form.get("password") == c["web"]["password"]):
                session["logged_in"] = True
                session.permanent = True
                return redirect(url_for("dashboard"))
            flash("Invalid credentials", "error")
        return render_template("login.html")

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # ── pages ───────────────────────────────────────────────────
    @app.route("/")
    @login_required
    def dashboard():
        c = cfg_mgr.load()
        with db.get_connection() as conn:
            stats = db.get_stats(conn)
            states = {s["device_id"]: s for s in db.list_devices(conn)}
            runs = db.recent_runs(conn, 8)
        devices = [_device_view(c, d, states.get(d["id"])) for d in c["devices"]]
        return render_template("dashboard.html", active="dash", dev_mode=_dev_mode(),
                               stats=stats, devices=devices, runs=runs,
                               hrms=c["hrms"], site=c["site"], drivers=_driver_names())

    @app.route("/devices/<device_id>")
    @login_required
    def device_detail(device_id):
        c = cfg_mgr.load()
        d = cfg_mgr.get_device(c, device_id)
        if not d:
            flash(f"Unknown device {device_id}", "error")
            return redirect(url_for("dashboard"))
        with db.get_connection() as conn:
            state = db.get_device(conn, device_id)
            stats = db.get_stats(conn, device_id)
            runs = db.recent_runs(conn, 8)
        view = _device_view(c, d, state)
        return render_template("device_detail.html", active="dash", device=view,
                               stats=stats, runs=[r for r in runs if r["device_id"] == device_id],
                               dev_mode=_dev_mode())

    @app.route("/mapping")
    @login_required
    def mapping_page():
        return render_template("mapping.html", active="mapping", dev_mode=_dev_mode())

    @app.route("/employees")
    @login_required
    def employees_page():
        return render_template("employees.html", active="employees",
                               hrms=cfg_mgr.load()["hrms"], dev_mode=_dev_mode())

    @app.route("/help")
    @login_required
    def help_page():
        return render_template("help.html", active="help")

    @app.route("/provisioning")
    @login_required
    def provisioning_page():
        c = cfg_mgr.load()
        devices = [d for d in c["devices"] if d.get("flows", {}).get("provisioning")
                   or True]  # show all; UI marks which have provisioning on
        with db.get_connection() as conn:
            runs = [r for r in db.recent_runs(conn, 20, "provisioning")]
        views = [_device_view(c, d, None) for d in devices]
        return render_template("provisioning.html", active="prov", devices=views, runs=runs,
                               dev_mode=_dev_mode())

    @app.route("/commands")
    @login_required
    def commands_page():
        c = cfg_mgr.load()
        views = [_device_view(c, d, None) for d in c["devices"]]
        return render_template("commands.html", active="cmd", devices=views, dev_mode=_dev_mode())

    @app.route("/entries")
    @login_required
    def entries_page():
        a = request.args
        limit = int(a.get("limit", 100))
        offset = int(a.get("offset", 0))
        f = {
            "device": a.get("device") or None,
            "direction": a.get("direction") or None,
            "uid": a.get("uid") or None,
            "since": a.get("since") or None,
            "until": a.get("until") or None,
            "status": a.get("status") or None,   # synced|pending
        }
        c = cfg_mgr.load()
        with db.get_connection() as conn:
            device_ids = sorted(set([d["id"] for d in c["devices"]]) | set(db.distinct_device_ids(conn)))
        # rows are lazy-loaded by the page via /api/entries (infinite scroll)
        return render_template("entries.html", active="entries", f=f, devices=device_ids)

    def _resolve_names(conn, rows):
        names = _employee_names()
        mp = {(m["device_id"], m["device_uid"]): m["employee_ext_id"] for m in db.list_mappings(conn)}
        for r in rows:
            ext = r.get("employee_ext_id") or mp.get((r["device_id"], r["device_uid"])) or mp.get(("*", r["device_uid"]))
            r["employee_ext_id"] = ext
            r["employee_name"] = names.get(ext) if ext else None
        return rows

    @app.route("/api/entries")
    @login_required
    def api_entries():
        a = request.args
        limit = min(int(a.get("limit", 100)), 500)
        offset = int(a.get("offset", 0))
        synced = {"synced": True, "pending": False}.get(a.get("status"))
        with db.get_connection() as conn:
            rows, total = db.list_attendances(
                conn, limit, offset, a.get("device") or None, synced,
                a.get("direction") or None, a.get("uid") or None,
                a.get("since") or None, a.get("until") or None)
            _resolve_names(conn, rows)
        return jsonify({"rows": rows, "total": total, "offset": offset, "limit": limit})

    @app.route("/logs")
    @login_required
    def logs_page():
        return render_template("logs.html", active="logs")

    @app.route("/config", methods=["GET"])
    @login_required
    def config_page():
        c = cfg_mgr.load()
        return render_template("config.html", active="config", cfg=c,
                               drivers=available_drivers(), backends=available_connectors())

    @app.route("/config", methods=["POST"])
    @login_required
    def config_save():
        c = cfg_mgr.load()
        f = request.form
        c["site"]["name"] = f.get("site_name", c["site"]["name"])
        c["site"]["timezone"] = f.get("site_timezone", c["site"]["timezone"])
        # HRMS
        c["hrms"]["connection"]["url"] = f.get("hrms_url", c["hrms"]["connection"]["url"])
        for k in ("api_key", "api_secret"):
            v = f.get(f"hrms_{k}", "").strip()
            if v and "••" not in v:
                c["hrms"]["connection"][k] = v
        c["hrms"]["options"]["device_id_field"] = f.get("hrms_device_field",
                                                         c["hrms"]["options"].get("device_id_field"))
        # sync intervals
        c["sync"]["attendance"]["interval_seconds"] = int(f.get("att_interval",
                                                          c["sync"]["attendance"]["interval_seconds"]))
        c["sync"]["provisioning"]["interval_seconds"] = int(f.get("prov_interval",
                                                            c["sync"]["provisioning"]["interval_seconds"]))
        # web
        c["web"]["username"] = f.get("web_username", c["web"]["username"])
        pw = f.get("web_password", "").strip()
        if pw and "••" not in pw:
            c["web"]["password"] = pw
        c["web"]["port"] = int(f.get("web_port", c["web"]["port"]))
        c["logging"]["level"] = f.get("log_level", c["logging"]["level"])

        errors = cfg_mgr.validate(c)
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("config_page"))
        cfg_mgr.save(c)
        flash("Configuration saved. Restart the service for device/flow changes to take effect.", "success")
        return redirect(url_for("config_page"))

    # ── API: stats & devices ────────────────────────────────────
    @app.route("/api/stats")
    @login_required
    def api_stats():
        with db.get_connection() as conn:
            return jsonify(db.get_stats(conn))

    @app.route("/api/stats/activity")
    @login_required
    def api_activity():
        days = int(request.args.get("days", 14))
        with db.get_connection() as conn:
            return jsonify({"days": days, "activity": db.attendance_activity(conn, days),
                            "devices": db.device_breakdown(conn)})

    @app.route("/api/devices")
    @login_required
    def api_devices():
        c = cfg_mgr.load()
        with db.get_connection() as conn:
            states = {s["device_id"]: s for s in db.list_devices(conn)}
        return jsonify({"devices": [_device_view(c, d, states.get(d["id"])) for d in c["devices"]]})

    @app.route("/api/drivers")
    @login_required
    def api_drivers():
        return jsonify({"drivers": available_drivers(), "connectors": available_connectors()})

    @app.route("/api/devices", methods=["POST"])
    @login_required
    def api_add_device():
        payload = request.json or {}
        c = cfg_mgr.load()
        dev = _device_from_payload(payload, existing=None)
        if cfg_mgr.get_device(c, dev["id"]):
            return jsonify({"ok": False, "error": f"device id '{dev['id']}' already exists"}), 400
        errs = _validate_device(dev)
        if errs:
            return jsonify({"ok": False, "error": "; ".join(errs)}), 400
        c["devices"].append(dev)
        cfg_mgr.save(c)
        with db.get_connection() as conn:
            db.upsert_device(conn, dev["id"], dev["driver"])
        return jsonify({"ok": True, "id": dev["id"], "restart": True})

    @app.route("/api/devices/<device_id>/config")
    @login_required
    def api_device_config(device_id):
        import copy
        c = cfg_mgr.load()
        d = cfg_mgr.get_device(c, device_id)
        if not d:
            return jsonify({"ok": False, "error": "unknown device"}), 404
        dd = copy.deepcopy(d)
        if dd.get("connection", {}).get("password"):
            dd["connection"]["password"] = "********"
        return jsonify({"ok": True, "device": dd, "drivers": _driver_names()})

    @app.route("/api/devices/<device_id>", methods=["PUT"])
    @login_required
    def api_update_device(device_id):
        payload = request.json or {}
        c = cfg_mgr.load()
        existing = cfg_mgr.get_device(c, device_id)
        if not existing:
            return jsonify({"ok": False, "error": "unknown device"}), 404
        dev = _device_from_payload(payload, existing=existing)
        dev["id"] = device_id  # id is immutable on edit (renaming would orphan data)
        errs = _validate_device(dev)
        if errs:
            return jsonify({"ok": False, "error": "; ".join(errs)}), 400
        c["devices"] = [dev if x["id"] == device_id else x for x in c["devices"]]
        cfg_mgr.save(c)
        with db.get_connection() as conn:
            db.upsert_device(conn, dev["id"], dev["driver"])
        return jsonify({"ok": True, "restart": True})

    @app.route("/api/devices/<device_id>", methods=["DELETE"])
    @login_required
    def api_delete_device(device_id):
        c = cfg_mgr.load()
        if not cfg_mgr.get_device(c, device_id):
            return jsonify({"ok": False, "error": "unknown device"}), 404
        if len(c["devices"]) <= 1:
            return jsonify({"ok": False, "error": "cannot remove the only device"}), 400
        c["devices"] = [x for x in c["devices"] if x["id"] != device_id]
        cfg_mgr.save(c)
        return jsonify({"ok": True, "restart": True})

    @app.route("/api/devices/<device_id>/test", methods=["POST"])
    @login_required
    def api_test_device(device_id):
        c = cfg_mgr.load()
        d = cfg_mgr.get_device(c, device_id)
        if not d:
            return jsonify({"ok": False, "error": "unknown device"}), 404
        return jsonify(build_driver(d).test_connection().to_dict())

    @app.route("/api/devices/<device_id>/attendance")
    @login_required
    def api_device_attendance(device_id):
        """Live attendance straight off the device — no DB write, no HRMS push."""
        c = cfg_mgr.load()
        d = cfg_mgr.get_device(c, device_id)
        if not d:
            return jsonify({"ok": False, "error": "unknown device"}), 404
        try:
            ev = build_driver(d).fetch_attendance()
            ev = sorted(ev, key=lambda e: e.timestamp, reverse=True)[:300]
            with db.get_connection() as conn:
                recs = []
                for e in ev:
                    emp = mapping.resolve(conn, device_id, e.device_uid, None)  # local-only, no HRMS calls
                    recs.append({"device_uid": e.device_uid, "time": e.timestamp.isoformat(),
                                 "direction": e.direction.value, "employee": emp})
            return jsonify({"ok": True, "count": len(recs), "records": recs})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/devices/<device_id>/users")
    @login_required
    def api_device_users(device_id):
        c = cfg_mgr.load()
        d = cfg_mgr.get_device(c, device_id)
        if not d:
            return jsonify({"ok": False, "error": "unknown device"}), 404
        try:
            return jsonify({"ok": True, "users": [u.to_dict() for u in build_driver(d).list_users()]})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/test/hrms", methods=["POST"])
    @login_required
    def api_test_hrms():
        return jsonify(build_connector(cfg_mgr.load()["hrms"]).test_connection().to_dict())

    # ── API: flows ──────────────────────────────────────────────
    @app.route("/api/sync", methods=["POST"])
    @login_required
    def api_sync():
        data = request.json or {}
        flow = data.get("flow", "attendance")
        _run_flow_async(flow, data.get("device_id"))
        return jsonify({"status": "started", "flow": flow})

    # ── API: mappings ───────────────────────────────────────────
    @app.route("/api/mappings")
    @login_required
    def api_mappings():
        with db.get_connection() as conn:
            return jsonify({"mappings": mapping.all_mappings(conn),
                            "unmapped": mapping.unmapped(conn)})

    @app.route("/api/mappings", methods=["POST"])
    @login_required
    def api_add_mapping():
        d = request.json or {}
        uid, ext = d.get("device_uid"), d.get("employee_ext_id")
        if not uid or not ext:
            return jsonify({"ok": False, "error": "device_uid and employee_ext_id required"}), 400
        with db.get_connection() as conn:
            mapping.set_manual(conn, d.get("device_id", "*"), uid, ext)
        wrote_hrms = None
        if d.get("write_hrms"):
            try:
                wrote_hrms = build_connector(cfg_mgr.load()["hrms"]).set_device_uid(ext, uid)
            except Exception as exc:
                log.warning("write-back to HRMS failed for %s: %s", ext, exc)
                wrote_hrms = False
        return jsonify({"ok": True, "wrote_hrms": wrote_hrms})

    @app.route("/api/mappings/<device_id>/<device_uid>", methods=["DELETE"])
    @login_required
    def api_del_mapping(device_id, device_uid):
        with db.get_connection() as conn:
            ok = mapping.remove(conn, device_id, device_uid)
        return jsonify({"ok": ok})

    @app.route("/api/mappings/sync-hrms", methods=["POST"])
    @login_required
    def api_sync_mappings():
        try:
            with db.get_connection() as conn:
                res = mapping.sync_from_hrms(conn, build_connector(cfg_mgr.load()["hrms"]))
            return jsonify({"ok": True, "result": res})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/mappings/export")
    @login_required
    def api_export_mappings():
        with db.get_connection() as conn:
            return mapping.export_csv(conn), 200, {"Content-Type": "text/csv; charset=utf-8"}

    @app.route("/api/mappings/import", methods=["POST"])
    @login_required
    def api_import_mappings():
        content = request.data.decode("utf-8") if request.data else ""
        if not content:
            return jsonify({"ok": False, "error": "CSV content required"}), 400
        with db.get_connection() as conn:
            return jsonify({"ok": True, "result": mapping.import_csv(conn, content)})

    @app.route("/api/employees")
    @login_required
    def api_employees():
        q = (request.args.get("q") or "").lower()
        want_all = request.args.get("all")
        try:
            emps = build_connector(cfg_mgr.load()["hrms"]).list_employees()
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500
        with db.get_connection() as conn:
            mapped_ext = {m["employee_ext_id"] for m in db.list_mappings(conn)}
        items = [{"ext_id": e.ext_id, "name": e.name, "code": e.code,
                  "department": e.department, "active": e.active,
                  "mapped": (e.ext_id in mapped_ext) or bool(e.code)}
                 for e in emps if not q or q in e.name.lower() or q in e.ext_id.lower()]
        return jsonify({"ok": True, "total": len(emps),
                        "employees": items if want_all else items[:50]})

    # ── API: commands ───────────────────────────────────────────
    @app.route("/api/commands", methods=["GET"])
    @login_required
    def api_list_commands():
        with db.get_connection() as conn:
            return jsonify({"commands": db.list_commands(conn, 50)})

    @app.route("/api/commands", methods=["POST"])
    @login_required
    def api_enqueue_command():
        d = request.json or {}
        if not d.get("device_id") or not d.get("type"):
            return jsonify({"ok": False, "error": "device_id and type required"}), 400
        cid = cmd_engine.enqueue(d["device_id"], d["type"], d.get("payload"), created_by="ui")
        # drain promptly so the UI feels responsive
        threading.Thread(target=lambda: cmd_engine.drain(cfg_mgr.load()), daemon=True).start()
        return jsonify({"ok": True, "command_id": cid})

    # ── API: logs & dumps ───────────────────────────────────────
    _LOG_FILES = {"connector.log", "sync.log"}

    @app.route("/api/logs")
    @login_required
    def api_logs():
        f = request.args.get("file", "connector.log")
        if f not in _LOG_FILES:
            return jsonify({"lines": [], "error": "unknown log file"}), 400
        n = int(request.args.get("n", 200))
        return jsonify({"lines": tail(LOG_DIR / f, n)})

    @app.route("/api/logs/download")
    @login_required
    def api_logs_download():
        f = request.args.get("file", "connector.log")
        if f not in _LOG_FILES:
            return "unknown log file", 400
        path = LOG_DIR / f
        body = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        return body, 200, {"Content-Type": "text/plain; charset=utf-8",
                           "Content-Disposition": f"attachment; filename={f}"}

    @app.route("/api/dump/capture", methods=["POST"])
    @login_required
    def api_capture_dump():
        from connector.device_dump import capture_device_data
        c = cfg_mgr.load()
        device_id = (request.json or {}).get("device_id")
        d = cfg_mgr.get_device(c, device_id) if device_id else c["devices"][0]
        try:
            return jsonify({"ok": True, "dump": capture_device_data(d)["metadata"]})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/dump/list")
    @login_required
    def api_list_dumps():
        from connector.device_dump import list_device_dumps
        return jsonify({"ok": True, "dumps": list_device_dumps()})
