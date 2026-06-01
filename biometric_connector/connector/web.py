"""
connector/web.py — Flask web UI.

Routes
------
GET  /            — dashboard (stats, last sync)
GET  /config      — config editor
POST /config      — save config
GET  /logs        — live log viewer
GET  /api/stats   — JSON stats
GET  /api/logs    — last N log lines (JSON)
POST /api/sync    — trigger an immediate sync
POST /api/test/device   — test device connection
POST /api/test/frappe   — test Frappe connection
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)

from config import manager as cfg_mgr
from connector import database as db
from connector.security import generate_secret

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR  = BASE_DIR / "logs"

# ─────────────────────────────────────────────────────────────
# App factory
# ─────────────────────────────────────────────────────────────

def create_app(cfg: dict) -> Flask:
    app = Flask(__name__)

    web_cfg = cfg.get("web", {})
    secret  = web_cfg.get("secret_key") or generate_secret()
    app.secret_key = secret

    # Inject cfg into app context so routes can access it
    app.config["BIOMETRIC_CFG"] = cfg

    # ── Auth ────────────────────────────────────────────────

    def login_required(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if not session.get("logged_in"):
                return redirect(url_for("login"))
            return f(*args, **kwargs)
        return decorated

    # ── Routes ──────────────────────────────────────────────

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            current_cfg = cfg_mgr.load()
            username = request.form.get("username", "")
            password = request.form.get("password", "")
            if (
                username == current_cfg["web"]["username"]
                and password == current_cfg["web"]["password"]
            ):
                session["logged_in"] = True
                session.permanent = True
                return redirect(url_for("dashboard"))
            flash("Invalid credentials", "error")
        return render_template_string(_LOGIN_HTML)

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/")
    @login_required
    def dashboard():
        with db.get_connection() as conn:
            stats = db.get_stats(conn)
        return render_template_string(_DASHBOARD_HTML, stats=stats)

    @app.route("/config", methods=["GET"])
    @login_required
    def config_page():
        current = cfg_mgr.load()
        # Mask secrets for display
        display = json.loads(json.dumps(current))
        for field in ["api_key", "api_secret"]:
            v = display["frappe"].get(field, "")
            if v:
                display["frappe"][field] = v[:4] + "••••••••"
        for field in ["password", "secret_key"]:
            v = display["web"].get(field, "")
            if v:
                display["web"][field] = "••••••••"
        return render_template_string(_CONFIG_HTML, cfg=current, display=display)

    @app.route("/config", methods=["POST"])
    @login_required
    def config_save():
        current = cfg_mgr.load()
        form = request.form

        # Helper: only update if the user typed something that isn't all bullets
        def _pick(new_val: str, existing: str) -> str:
            stripped = new_val.strip()
            if stripped and "••" not in stripped:
                return stripped
            return existing

        current["device"]["ip"]               = form.get("device_ip",            current["device"]["ip"])
        current["device"]["port"]             = int(form.get("device_port",      current["device"]["port"]))
        current["device"]["timeout"]          = int(form.get("device_timeout",   current["device"]["timeout"]))
        current["device"]["retries"]          = int(form.get("device_retries",   current["device"].get("retries", 3)))
        current["frappe"]["url"]              = form.get("frappe_url",            current["frappe"]["url"])
        current["frappe"]["api_key"]          = _pick(form.get("frappe_api_key", ""), current["frappe"]["api_key"])
        current["frappe"]["api_secret"]       = _pick(form.get("frappe_api_secret", ""), current["frappe"]["api_secret"])
        current["sync"]["interval_seconds"]   = int(form.get("sync_interval",    current["sync"]["interval_seconds"]))
        current["sync"]["batch_size"]         = int(form.get("sync_batch",       current["sync"].get("batch_size", 200)))
        current["web"]["username"]            = form.get("web_username",          current["web"]["username"])
        new_pw = form.get("web_password", "")
        if new_pw and "••" not in new_pw:
            current["web"]["password"] = new_pw
        current["web"]["port"]               = int(form.get("web_port",          current["web"].get("port", 5000)))
        current["logging"]["level"]          = form.get("log_level",             current["logging"].get("level", "INFO"))

        errors = cfg_mgr.validate(current)
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("config_page"))

        cfg_mgr.save(current)
        # Update in-memory cfg too
        app.config["BIOMETRIC_CFG"].update(current)
        flash("Configuration saved successfully", "success")
        return redirect(url_for("config_page"))

    @app.route("/logs")
    @login_required
    def logs_page():
        return render_template_string(_LOGS_HTML)

    # ── API ──────────────────────────────────────────────────

    @app.route("/api/stats")
    @login_required
    def api_stats():
        with db.get_connection() as conn:
            stats = db.get_stats(conn)
        return jsonify(stats)

    @app.route("/api/logs")
    @login_required
    def api_logs():
        log_file = LOG_DIR / request.args.get("file", "connector.log")
        n = int(request.args.get("n", 200))
        lines = _tail(log_file, n)
        return jsonify({"lines": lines})

    @app.route("/api/sync", methods=["POST"])
    @login_required
    def api_sync_now():
        current_cfg = cfg_mgr.load()

        def _do():
            from connector.sync import run_sync
            try:
                run_sync(current_cfg)
            except Exception as exc:
                log.exception("Manual sync error: %s", exc)

        threading.Thread(target=_do, daemon=True, name="manual-sync").start()
        return jsonify({"status": "started"})

    @app.route("/api/test/device", methods=["POST"])
    @login_required
    def api_test_device():
        current_cfg = cfg_mgr.load()
        from connector.device import test_connection
        result = test_connection(
            ip      = current_cfg["device"]["ip"],
            port    = int(current_cfg["device"]["port"]),
            timeout = int(current_cfg["device"]["timeout"]),
        )
        return jsonify(result)

    @app.route("/api/test/frappe", methods=["POST"])
    @login_required
    def api_test_frappe():
        current_cfg = cfg_mgr.load()
        from connector.frappe_client import FrappeClient
        client = FrappeClient(
            url        = current_cfg["frappe"]["url"],
            api_key    = current_cfg["frappe"]["api_key"],
            api_secret = current_cfg["frappe"]["api_secret"],
        )
        result = client.ping()
        return jsonify(result)

    return app


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _tail(path: Path, n: int) -> list[str]:
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.readlines()[-n:]
    except Exception:
        return []


# ─────────────────────────────────────────────────────────────
# HTML templates  (single-file, no Jinja2 template dir needed)
# ─────────────────────────────────────────────────────────────

_BASE_STYLE = """
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root {
    --bg: #0f1117; --surface: #1a1d27; --border: #2a2d3a;
    --accent: #4f7cff; --accent2: #00d4aa;
    --text: #e2e8f0; --muted: #8892a4; --danger: #ff5c5c; --warn: #f5a623;
    --success: #00c48c;
    font-family: 'JetBrains Mono', 'Fira Code', monospace;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text); min-height: 100vh; }
  nav {
    background: var(--surface); border-bottom: 1px solid var(--border);
    padding: 0 1.5rem; display: flex; align-items: center; gap: 1.5rem; height: 54px;
  }
  nav .logo { color: var(--accent); font-weight: 700; font-size: 1rem; letter-spacing: 0.05em; }
  nav a { color: var(--muted); text-decoration: none; font-size: 0.85rem; }
  nav a:hover { color: var(--text); }
  nav a.active { color: var(--accent); }
  nav .spacer { flex: 1; }
  .container { max-width: 960px; margin: 0 auto; padding: 2rem 1.5rem; }
  h1 { font-size: 1.3rem; font-weight: 600; margin-bottom: 1.5rem; color: var(--text); }
  h2 { font-size: 1rem; font-weight: 600; margin-bottom: 1rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.1em; }
  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 8px; padding: 1.25rem; margin-bottom: 1rem;
  }
  .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }
  .grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 1rem; margin-bottom: 1.5rem; }
  .stat-card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 8px; padding: 1rem; text-align: center;
  }
  .stat-card .value { font-size: 2rem; font-weight: 700; color: var(--accent); }
  .stat-card .label { font-size: 0.75rem; color: var(--muted); margin-top: 0.25rem; }
  label { display: block; font-size: 0.75rem; color: var(--muted); margin-bottom: 0.35rem; margin-top: 0.75rem; }
  input, select {
    width: 100%; background: var(--bg); border: 1px solid var(--border);
    color: var(--text); border-radius: 5px; padding: 0.5rem 0.75rem;
    font-family: inherit; font-size: 0.85rem;
  }
  input:focus, select:focus { outline: none; border-color: var(--accent); }
  .btn {
    display: inline-block; padding: 0.5rem 1.25rem; border-radius: 5px;
    border: none; cursor: pointer; font-family: inherit; font-size: 0.85rem;
    font-weight: 600; transition: opacity 0.15s;
  }
  .btn:hover { opacity: 0.85; }
  .btn-primary { background: var(--accent); color: #fff; }
  .btn-secondary { background: var(--border); color: var(--text); }
  .btn-success  { background: var(--success); color: #000; }
  .btn-danger   { background: var(--danger); color: #fff; }
  .flash { padding: 0.7rem 1rem; border-radius: 5px; margin-bottom: 1rem; font-size: 0.85rem; }
  .flash.error   { background: rgba(255,92,92,0.15); border: 1px solid var(--danger); color: var(--danger); }
  .flash.success { background: rgba(0,196,140,0.15); border: 1px solid var(--success); color: var(--success); }
  .badge {
    display: inline-block; padding: 0.15rem 0.5rem; border-radius: 4px;
    font-size: 0.7rem; font-weight: 700;
  }
  .badge-success { background: rgba(0,196,140,0.2); color: var(--success); }
  .badge-warn    { background: rgba(245,166,35,0.2); color: var(--warn); }
  .badge-danger  { background: rgba(255,92,92,0.2); color: var(--danger); }
  .badge-info    { background: rgba(79,124,255,0.2); color: var(--accent); }
  .actions { display: flex; gap: 0.75rem; margin-bottom: 1.5rem; flex-wrap: wrap; }
  #test-result { font-size: 0.8rem; margin-top: 0.5rem; color: var(--muted); }
  @media (max-width: 600px) {
    .grid-2, .grid-4 { grid-template-columns: 1fr; }
  }
</style>
"""

_NAV = """
<nav>
  <span class="logo">⬡ OPTERP Biometrics</span>
  <a href="/" class="{{ 'active' if active=='dash' else '' }}">Dashboard</a>
  <a href="/config" class="{{ 'active' if active=='config' else '' }}">Config</a>
  <a href="/logs" class="{{ 'active' if active=='logs' else '' }}">Logs</a>
  <span class="spacer"></span>
  <a href="/logout">Logout</a>
</nav>
"""

# ── Login ────────────────────────────────────────────────────

_LOGIN_HTML = f"""<!DOCTYPE html><html><head>{_BASE_STYLE}<title>Login</title></head><body>
<style>
  .login-wrap {{ display:flex; align-items:center; justify-content:center; min-height:100vh; }}
  .login-box {{ background:var(--surface); border:1px solid var(--border); border-radius:10px;
                padding:2.5rem 2rem; width:340px; }}
  .login-box h1 {{ font-size:1.1rem; margin-bottom:1.5rem; color:var(--accent); text-align:center; }}
  .login-box .btn {{ width:100%; margin-top:1.25rem; padding:0.65rem; }}
</style>
<div class="login-wrap"><div class="login-box">
  <h1>⬡ Biometric Connector</h1>
  {{% for cat, msg in get_flashed_messages(with_categories=True) %}}
  <div class="flash {{{{ cat }}}}">{{{{ msg }}}}</div>
  {{% endfor %}}
  <form method="POST">
    <label>Username</label><input name="username" type="text" autocomplete="username" required>
    <label>Password</label><input name="password" type="password" autocomplete="current-password" required>
    <button class="btn btn-primary" type="submit">Sign In</button>
  </form>
</div></div></body></html>
"""

# ── Dashboard ────────────────────────────────────────────────

_DASHBOARD_HTML = f"""<!DOCTYPE html><html><head>{_BASE_STYLE}<title>Dashboard</title></head><body>
{_NAV.replace("active=='dash'","active=='dash'")}
<div class="container">
  <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:1.5rem;">
    <h1>Dashboard</h1>
    <div class="actions" style="margin:0;">
      <button class="btn btn-primary" onclick="syncNow()">↻ Sync Now</button>
      <button class="btn btn-secondary" onclick="testDevice()">⚡ Test Device</button>
      <button class="btn btn-secondary" onclick="testFrappe()">🔗 Test OPTERP Connection</button>
    </div>
  </div>
  <div id="test-result"></div>
  <div class="grid-4">
    <div class="stat-card"><div class="value" id="s-total">{{{{ stats.total }}}}</div><div class="label">Total Records</div></div>
    <div class="stat-card"><div class="value" id="s-synced" style="color:var(--success)">{{{{ stats.synced }}}}</div><div class="label">Synced</div></div>
    <div class="stat-card"><div class="value" id="s-pending" style="color:var(--warn)">{{{{ stats.pending }}}}</div><div class="label">Pending</div></div>
    <div class="stat-card"><div class="value" id="s-dead" style="color:var(--danger)">{{{{ stats.dead_letter }}}}</div><div class="label">Dead Letter</div></div>
  </div>
  {{% if stats.last_run %}}
  <div class="card">
    <h2>Last Sync Run</h2>
    <div style="display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:1rem;">
      <div><div style="color:var(--muted);font-size:0.75rem;">Status</div>
           <span class="badge {{% if stats.last_run.status=='success' %}}badge-success{{% elif stats.last_run.status=='partial' %}}badge-warn{{% else %}}badge-danger{{% endif %}}">
             {{{{ stats.last_run.status|upper }}}}
           </span></div>
      <div><div style="color:var(--muted);font-size:0.75rem;">Started</div><div style="font-size:0.85rem;">{{{{ stats.last_run.started_at or '—' }}}}</div></div>
      <div><div style="color:var(--muted);font-size:0.75rem;">Fetched</div><div style="font-size:0.85rem;">{{{{ stats.last_run.records_fetched }}}}</div></div>
      <div><div style="color:var(--muted);font-size:0.75rem;">New</div><div style="font-size:0.85rem;">{{{{ stats.last_run.records_new }}}}</div></div>
      <div><div style="color:var(--muted);font-size:0.75rem;">Pushed</div><div style="font-size:0.85rem;">{{{{ stats.last_run.records_pushed }}}}</div></div>
      <div><div style="color:var(--muted);font-size:0.75rem;">Failed</div><div style="font-size:0.85rem;">{{{{ stats.last_run.records_failed }}}}</div></div>
    </div>
    {{% if stats.last_run.error %}}<div style="margin-top:0.75rem; font-size:0.8rem; color:var(--danger);">Error: {{{{ stats.last_run.error }}}}</div>{{% endif %}}
  </div>
  {{% endif %}}
</div>
<script>
function showResult(msg, ok) {{
  const el = document.getElementById('test-result');
  el.style.color = ok ? 'var(--success)' : 'var(--danger)';
  el.textContent = msg;
  setTimeout(() => el.textContent = '', 6000);
}}
async function syncNow() {{
  showResult('Sync triggered…', true);
  const r = await fetch('/api/sync', {{method:'POST'}});
  const d = await r.json();
  showResult('Sync started in background', true);
}}
async function testDevice() {{
  showResult('Testing device connection…', true);
  const r = await fetch('/api/test/device', {{method:'POST'}});
  const d = await r.json();
  showResult(d.ok ? `Device OK — Serial: ${{d.serial}}, Users: ${{d.users}}` : `Device FAIL: ${{d.error}}`, d.ok);
}}
async function testFrappe() {{
  showResult('Testing Frappe connection…', true);
  const r = await fetch('/api/test/frappe', {{method:'POST'}});
  const d = await r.json();
  showResult(d.ok ? 'Frappe OK' : `Frappe FAIL: ${{d.error || 'HTTP ' + d.status_code}}`, d.ok);
}}
// Auto-refresh stats every 30s
setInterval(async () => {{
  const r = await fetch('/api/stats');
  const d = await r.json();
  document.getElementById('s-total').textContent   = d.total;
  document.getElementById('s-synced').textContent  = d.synced;
  document.getElementById('s-pending').textContent = d.pending;
  document.getElementById('s-dead').textContent    = d.dead_letter;
}}, 30000);
</script>
</body></html>
"""

# ── Config ────────────────────────────────────────────────────

_CONFIG_HTML = f"""<!DOCTYPE html><html><head>{_BASE_STYLE}<title>Configuration</title></head><body>
{_NAV}
<div class="container">
  <h1>Configuration</h1>
  {{% for cat, msg in get_flashed_messages(with_categories=True) %}}
  <div class="flash {{{{ cat }}}}">{{{{ msg }}}}</div>
  {{% endfor %}}
  <form method="POST">
    <div class="card">
      <h2>Device</h2>
      <div class="grid-2">
        <div><label>IP Address</label><input name="device_ip" value="{{{{ cfg.device.ip }}}}" required></div>
        <div><label>Port</label><input name="device_port" type="number" value="{{{{ cfg.device.port }}}}" min="1" max="65535"></div>
        <div><label>Timeout (s)</label><input name="device_timeout" type="number" value="{{{{ cfg.device.timeout }}}}" min="1"></div>
        <div><label>Connection Retries</label><input name="device_retries" type="number" value="{{{{ cfg.device.retries }}}}" min="1" max="10"></div>
      </div>
    </div>
    <div class="card">
      <h2>OPTERP</h2>
      <label>URL</label><input name="frappe_url" value="{{{{ cfg.frappe.url }}}}" placeholder="https://your-site.erpnext.com" required>
      <div class="grid-2">
        <div><label>API Key</label><input name="frappe_api_key" value="{{{{ display.frappe.api_key }}}}" placeholder="Leave blank to keep existing"></div>
        <div><label>API Secret</label><input name="frappe_api_secret" value="{{{{ display.frappe.api_secret }}}}" placeholder="Leave blank to keep existing" type="password"></div>
      </div>
    </div>
    <div class="card">
      <h2>Sync</h2>
      <div class="grid-2">
        <div><label>Interval (seconds)</label><input name="sync_interval" type="number" value="{{{{ cfg.sync.interval_seconds }}}}" min="10"></div>
        <div><label>Batch Size</label><input name="sync_batch" type="number" value="{{{{ cfg.sync.batch_size }}}}" min="1" max="1000"></div>
      </div>
    </div>
    <div class="card">
      <h2>Web UI</h2>
      <div class="grid-2">
        <div><label>Username</label><input name="web_username" value="{{{{ cfg.web.username }}}}" required></div>
        <div><label>Password</label><input name="web_password" type="password" placeholder="Leave blank to keep existing"></div>
        <div><label>Port</label><input name="web_port" type="number" value="{{{{ cfg.web.port }}}}" min="1" max="65535"></div>
        <div><label>Log Level</label>
          <select name="log_level">
            {{% for lvl in ['DEBUG','INFO','WARNING','ERROR'] %}}
            <option value="{{{{ lvl }}}}" {{{{ 'selected' if cfg.logging.level == lvl else '' }}}}>{{{{ lvl }}}}</option>
            {{% endfor %}}
          </select>
        </div>
      </div>
    </div>
    <div style="display:flex; gap:0.75rem;">
      <button class="btn btn-primary" type="submit">💾 Save Configuration</button>
      <button class="btn btn-secondary" type="button" onclick="window.location='/'">Cancel</button>
    </div>
  </form>
</div></body></html>
"""

# ── Logs ─────────────────────────────────────────────────────

_LOGS_HTML = f"""<!DOCTYPE html><html><head>{_BASE_STYLE}<title>Logs</title>
<style>
  #log-output {{
    background: #000; border: 1px solid var(--border); border-radius: 6px;
    padding: 1rem; font-size: 0.78rem; line-height: 1.6;
    height: calc(100vh - 220px); overflow-y: auto; white-space: pre;
    font-family: 'JetBrains Mono', monospace;
  }}
  .line-ERROR  {{ color: var(--danger); }}
  .line-WARNING {{ color: var(--warn); }}
  .line-INFO   {{ color: var(--text); }}
  .line-DEBUG  {{ color: var(--muted); }}
</style>
</head><body>
{_NAV}
<div class="container">
  <div style="display:flex; align-items:center; gap:1rem; margin-bottom:1rem;">
    <h1 style="margin:0;">Logs</h1>
    <select id="log-file" style="width:180px;">
      <option value="connector.log">connector.log</option>
      <option value="sync.log">sync.log</option>
    </select>
    <label style="display:flex; align-items:center; gap:0.4rem; margin:0; font-size:0.8rem;">
      <input type="checkbox" id="auto-refresh" checked> Auto-refresh
    </label>
    <button class="btn btn-secondary" onclick="load()">↻ Refresh</button>
  </div>
  <div id="log-output">Loading…</div>
</div>
<script>
let timer;
function colorLine(line) {{
  const lvl = line.match(/\\s(ERROR|WARNING|INFO|DEBUG)\\s/)?.[1] || '';
  const cls = lvl ? 'line-' + lvl : '';
  const safe = line.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  return cls ? `<span class="${{cls}}">${{safe}}</span>` : safe;
}}
async function load() {{
  const file = document.getElementById('log-file').value;
  const r = await fetch(`/api/logs?file=${{file}}&n=300`);
  const d = await r.json();
  const el = document.getElementById('log-output');
  el.innerHTML = d.lines.map(colorLine).join('\\n') || '<span style="color:var(--muted)">No log entries yet.</span>';
  el.scrollTop = el.scrollHeight;
}}
function startAuto() {{ timer = setInterval(load, 5000); }}
function stopAuto()  {{ clearInterval(timer); }}
document.getElementById('auto-refresh').addEventListener('change', e => {{
  e.target.checked ? startAuto() : stopAuto();
}});
document.getElementById('log-file').addEventListener('change', load);
load();
startAuto();
</script>
</body></html>
"""
