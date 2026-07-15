"""
connector/cli.py — command-line interface.

    setup     first-run wizard
    start     run the orchestrator (all devices + flows + web UI)
    sync      run one flow once (--device, --flow)
    status    DB stats
    test      connectivity (device + HRMS)
    devices   list configured devices
    drivers   list available device drivers / HRMS backends
    dump      capture real device data for offline replay
    config    show / set configuration
"""
from __future__ import annotations

import json
import sys

import click

from config import manager as cfg_mgr
from connector.logger import setup as log_setup


@click.group()
def cli():
    """Biometric ↔ HRMS connector."""


# ── setup ───────────────────────────────────────────────────────
@cli.command()
def setup():
    """Interactive first-run wizard."""
    click.echo("\n⬡  Biometric Connector — Setup\n" + "─" * 42)
    cfg = cfg_mgr.load()
    dev = cfg["devices"][0]
    hrms = cfg["hrms"]["connection"]

    def ask(p, default, secret=False):
        return click.prompt(p, default=default, hide_input=secret, show_default=not secret)

    cfg["site"]["timezone"] = ask("Site timezone (IANA, e.g. Asia/Kathmandu)", cfg["site"]["timezone"])
    dev["id"] = ask("Device id", dev["id"])
    dev["driver"] = ask("Device driver", dev["driver"])
    dev["connection"]["ip"] = ask("Device IP", dev["connection"]["ip"])
    dev["connection"]["port"] = int(ask("Device port", dev["connection"]["port"]))
    hrms["url"] = ask("HRMS (Frappe) URL", hrms["url"])
    hrms["api_key"] = ask("Frappe API key", hrms["api_key"], secret=True)
    hrms["api_secret"] = ask("Frappe API secret", hrms["api_secret"], secret=True)
    cfg["web"]["username"] = ask("Web username", cfg["web"]["username"])
    cfg["web"]["password"] = ask("Web password", cfg["web"]["password"], secret=True)

    if not cfg["web"].get("secret_key"):
        from connector.security import generate_secret
        cfg["web"]["secret_key"] = generate_secret()

    errors = cfg_mgr.validate(cfg)
    if errors:
        click.echo("\n❌  Validation errors:", err=True)
        for e in errors:
            click.echo(f"   • {e}", err=True)
        sys.exit(1)
    cfg_mgr.save(cfg)
    click.echo("\n✅  Config saved and secrets encrypted. Run:  python run.py start\n")


# ── start ───────────────────────────────────────────────────────
@cli.command(name="reset-password")
@click.option("--user", default=None, help="Also set the web username")
@click.option("--password", default=None, help="New password (omit to be prompted securely)")
def reset_password(user, password):
    """Reset the web UI admin password."""
    cfg = cfg_mgr.load()
    if user:
        cfg["web"]["username"] = user
    if not password:
        password = click.prompt("New web password", hide_input=True, confirmation_prompt=True)
    if not password:
        click.echo("❌  Password cannot be empty.", err=True)
        sys.exit(1)
    cfg["web"]["password"] = password
    cfg_mgr.save(cfg)
    click.echo(f"✅  Web password updated for user '{cfg['web']['username']}' (encrypted on disk).")


@cli.command()
def start():
    """Start the orchestrator (devices + flows + web UI)."""
    cfg = cfg_mgr.load()
    errors = cfg_mgr.validate(cfg)
    if errors:
        click.echo("❌  Config errors — run `python run.py setup`:", err=True)
        for e in errors:
            click.echo(f"   • {e}", err=True)
        sys.exit(1)
    lc = cfg.get("logging", {})
    log_setup(lc.get("level", "INFO"), int(lc.get("max_bytes", 5_242_880)), int(lc.get("backup_count", 5)))
    from connector.orchestrator import run
    run(cfg)


# ── sync (one-shot) ─────────────────────────────────────────────
@cli.command(name="sync")
@click.option("--device", "device_id", default=None, help="Device id (default: all enabled)")
@click.option("--flow", type=click.Choice(["attendance", "provisioning", "templates", "commands", "corrections"]),
              default="attendance")
def sync_once(device_id, flow):
    """Run one flow once and print a JSON summary."""
    cfg = cfg_mgr.load()
    log_setup(cfg.get("logging", {}).get("level", "INFO"))
    from connector import database as db
    from connector.connectors import build_connector
    from connector.drivers import build_driver
    from connector.engine import attendance, commands, corrections, provisioning, templates
    db.initialise()

    if flow == "commands":
        click.echo(json.dumps({"processed": commands.drain(cfg)}, indent=2))
        return
    if flow == "corrections":
        click.echo(json.dumps(corrections.run(build_connector(cfg["hrms"]), cfg), indent=2, default=str))
        return

    devices = [cfg_mgr.get_device(cfg, device_id)] if device_id else cfg_mgr.enabled_devices(cfg)
    runner = {"attendance": attendance.run, "provisioning": provisioning.run, "templates": templates.run}[flow]
    out = []
    for d in filter(None, devices):
        out.append(runner(build_driver(d), build_connector(cfg["hrms"]), cfg))
    click.echo(json.dumps(out, indent=2, default=str))


# ── status ──────────────────────────────────────────────────────
@cli.command()
def status():
    """Show DB stats."""
    from connector import database as db
    db.initialise()
    with db.get_connection() as conn:
        stats = db.get_stats(conn)
        stats["devices"] = db.list_devices(conn)
    click.echo(json.dumps(stats, indent=2, default=str))


# ── test ────────────────────────────────────────────────────────
@cli.command()
@click.option("--device", "device_id", default=None)
def test(device_id):
    """Test device and HRMS connectivity."""
    cfg = cfg_mgr.load()
    from connector.connectors import build_connector
    from connector.drivers import build_driver

    devices = [cfg_mgr.get_device(cfg, device_id)] if device_id else cfg_mgr.enabled_devices(cfg)
    for d in filter(None, devices):
        r = build_driver(d).test_connection()
        click.echo(f"\nDevice {d['id']} {'✅' if r.ok else '❌'}")
        click.echo(json.dumps(r.to_dict(), indent=2, default=str))

    r = build_connector(cfg["hrms"]).test_connection()
    click.echo(f"\nHRMS {'✅' if r.ok else '❌'}")
    click.echo(json.dumps(r.to_dict(), indent=2, default=str))


# ── devices / drivers ───────────────────────────────────────────
@cli.command(name="devices")
def list_devices_cmd():
    """List configured devices."""
    cfg = cfg_mgr.load()
    for d in cfg["devices"]:
        flows = ",".join(k for k, v in d.get("flows", {}).items() if v)
        state = "enabled" if d.get("enabled", True) else "disabled"
        click.echo(f"  • {d['id']:<16} {d['driver']:<8} {state:<8} flows=[{flows}] "
                   f"{d.get('connection', {}).get('ip', '')}")


@cli.command(name="drivers")
def list_drivers_cmd():
    """List available device drivers and HRMS backends."""
    from connector.connectors import available_connectors
    from connector.drivers import available_drivers
    click.echo("Device drivers:")
    for d in available_drivers():
        click.echo(f"  • {d['name']:<10} {d['display_name']}")
    click.echo("HRMS backends:")
    for c in available_connectors():
        click.echo(f"  • {c['name']:<10} {c['display_name']}")


# ── dump ────────────────────────────────────────────────────────
@cli.command(name="dump")
@click.option("--name", "-n", default=None)
@click.option("--device", "device_id", default=None)
@click.option("--list", "list_", is_flag=True)
def dump_cmd(name, device_id, list_):
    """Capture real device data for offline (DEV_MODE) replay."""
    from connector.device_dump import capture_device_data, list_device_dumps
    if list_:
        for d in list_device_dumps():
            click.echo(f"  • {d['filename']}  users={d.get('user_count',0)} entries={d.get('entry_count',0)} "
                       f"captured={d.get('captured_at','?')}")
        return
    cfg = cfg_mgr.load()
    device = cfg_mgr.get_device(cfg, device_id) if device_id else cfg["devices"][0]
    try:
        dump = capture_device_data(device, filename=name)
        click.echo(f"✅  Captured {dump['metadata']['user_count']} users, "
                   f"{dump['metadata']['entry_count']} entries.")
        click.echo("    Replay with:  DEV_MODE=true python run.py start")
    except Exception as exc:
        click.echo(f"❌  Capture failed: {exc}", err=True)
        sys.exit(1)


# ── config ──────────────────────────────────────────────────────
@cli.group(name="config")
def config_grp():
    """View or update configuration."""


def _mask(cfg: dict) -> dict:
    m = json.loads(json.dumps(cfg))
    for k in ("api_key", "api_secret"):
        v = m.get("hrms", {}).get("connection", {}).get(k)
        if v:
            m["hrms"]["connection"][k] = v[:4] + "••••"
    for k in ("password", "secret_key"):
        if m.get("web", {}).get(k):
            m["web"][k] = "••••"
    for d in m.get("devices", []):
        if d.get("connection", {}).get("password"):
            d["connection"]["password"] = "••••"
    return m


@config_grp.command(name="show")
def config_show():
    """Print config with secrets masked."""
    click.echo(json.dumps(_mask(cfg_mgr.load()), indent=2))


@config_grp.command(name="set")
@click.argument("key")
@click.argument("value")
def config_set(key, value):
    """Set a value by dotted path, e.g.  hrms.connection.url  or  devices.0.connection.ip"""
    cfg = cfg_mgr.load()
    node = cfg
    parts = key.split(".")
    try:
        for p in parts[:-1]:
            node = node[int(p)] if p.isdigit() else node[p]
        last = parts[-1]
        cur = node[int(last)] if last.isdigit() else node.get(last) if isinstance(node, dict) else None
        if isinstance(cur, bool):
            value = value.lower() in ("1", "true", "yes", "on")
        elif isinstance(cur, int):
            value = int(value)
        if last.isdigit():
            node[int(last)] = value
        else:
            node[last] = value
    except (KeyError, IndexError, ValueError) as exc:
        click.echo(f"Invalid key path '{key}': {exc}", err=True)
        sys.exit(1)
    cfg_mgr.save(cfg)
    click.echo(f"✅  {key} = {value}")


if __name__ == "__main__":
    cli()
