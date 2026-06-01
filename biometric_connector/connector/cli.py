"""
connector/cli.py — Command-line interface.

Commands
--------
  setup       Interactive first-run wizard (generates key, sets secrets)
  start       Start the sync service (+ web UI)
  sync        Run one sync cycle and exit
  status      Print current stats from the local DB
  test        Test device and Frappe connections
  config show Show current config (secrets masked)
  config set  Set a config value from the command line
"""
from __future__ import annotations

import json
import sys

import click

from config import manager as cfg_mgr
from connector.logger import setup as log_setup


@click.group()
def cli():
    """Biometric ↔ ERPNext connector."""


# ─────────────────────────────────────────────────────────────
# setup
# ─────────────────────────────────────────────────────────────

@cli.command()
def setup():
    """Interactive first-run wizard."""
    click.echo("\n⬡  Biometric Connector — Setup Wizard\n" + "─" * 40)

    cfg = cfg_mgr.load()

    def _ask(prompt, default, secret=False):
        kw = {"default": default, "hide_input": secret, "show_default": not secret}
        return click.prompt(prompt, **kw)

    cfg["device"]["ip"]             = _ask("Device IP",            cfg["device"]["ip"])
    cfg["device"]["port"]           = int(_ask("Device Port",      cfg["device"]["port"]))
    cfg["frappe"]["url"]            = _ask("Frappe URL",           cfg["frappe"]["url"])
    cfg["frappe"]["api_key"]        = _ask("Frappe API Key",       cfg["frappe"]["api_key"],   secret=True)
    cfg["frappe"]["api_secret"]     = _ask("Frappe API Secret",    cfg["frappe"]["api_secret"],secret=True)
    cfg["web"]["username"]          = _ask("Web UI username",      cfg["web"]["username"])
    cfg["web"]["password"]          = _ask("Web UI password",      cfg["web"]["password"],     secret=True)

    # Generate Flask secret key if missing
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
    click.echo("\n✅  Config saved and secrets encrypted.")
    click.echo("    Run:  python run.py\n")


# ─────────────────────────────────────────────────────────────
# start
# ─────────────────────────────────────────────────────────────

@cli.command()
def start():
    """Start the sync service."""
    cfg = cfg_mgr.load()
    errors = cfg_mgr.validate(cfg)
    if errors:
        click.echo("❌  Config errors — run `python -m connector.cli setup`:", err=True)
        for e in errors:
            click.echo(f"   • {e}", err=True)
        sys.exit(1)

    log_cfg = cfg.get("logging", {})
    log_setup(
        level=log_cfg.get("level", "INFO"),
        max_bytes=int(log_cfg.get("max_bytes", 5_242_880)),
        backup_count=int(log_cfg.get("backup_count", 5)),
    )

    from connector.service import run
    run(cfg)


# ─────────────────────────────────────────────────────────────
# sync
# ─────────────────────────────────────────────────────────────

@cli.command(name="sync")
def sync_once():
    """Run one sync cycle and exit."""
    cfg = cfg_mgr.load()
    log_setup(cfg.get("logging", {}).get("level", "INFO"))
    from connector import database as db
    from connector.sync import run_sync
    db.initialise()
    summary = run_sync(cfg)
    click.echo(json.dumps(summary, indent=2, default=str))


# ─────────────────────────────────────────────────────────────
# status
# ─────────────────────────────────────────────────────────────

@cli.command()
def status():
    """Show DB stats."""
    from connector import database as db
    db.initialise()
    with db.get_connection() as conn:
        stats = db.get_stats(conn)
    click.echo(json.dumps(stats, indent=2, default=str))


# ─────────────────────────────────────────────────────────────
# test
# ─────────────────────────────────────────────────────────────

@cli.command()
@click.option("--device/--no-device", default=True)
@click.option("--frappe/--no-frappe", default=True)
def test(device, frappe):
    """Test connectivity to device and/or Frappe."""
    cfg = cfg_mgr.load()

    if device:
        from connector.device import test_connection
        result = test_connection(
            ip=cfg["device"]["ip"],
            port=int(cfg["device"]["port"]),
            timeout=int(cfg["device"]["timeout"]),
        )
        ok = "✅" if result["ok"] else "❌"
        click.echo(f"\nDevice {ok}")
        click.echo(json.dumps(result, indent=2))

    if frappe:
        from connector.frappe_client import FrappeClient
        client = FrappeClient(
            url=cfg["frappe"]["url"],
            api_key=cfg["frappe"]["api_key"],
            api_secret=cfg["frappe"]["api_secret"],
        )
        result = client.ping()
        ok = "✅" if result["ok"] else "❌"
        click.echo(f"\nFrappe {ok}")
        click.echo(json.dumps(result, indent=2))


# ─────────────────────────────────────────────────────────────
# config subgroup
# ─────────────────────────────────────────────────────────────

@cli.group(name="config")
def config_grp():
    """View or update configuration."""


@config_grp.command(name="show")
def config_show():
    """Print current config (secrets masked)."""
    cfg = cfg_mgr.load()
    masked = json.loads(json.dumps(cfg))
    for field in ["api_key", "api_secret"]:
        v = masked["frappe"].get(field, "")
        if v:
            masked["frappe"][field] = v[:4] + "••••••••"
    for field in ["password", "secret_key"]:
        v = masked["web"].get(field, "")
        if v:
            masked["web"][field] = "••••••••"
    click.echo(json.dumps(masked, indent=2))


@config_grp.command(name="set")
@click.argument("key")     # e.g. device.ip
@click.argument("value")
def config_set(key, value):
    """Set a config value by dotted key, e.g. device.ip 192.168.1.200"""
    cfg = cfg_mgr.load()
    parts = key.split(".")
    if len(parts) != 2:
        click.echo("Key must be in section.field format, e.g. device.ip", err=True)
        sys.exit(1)
    section, field = parts
    if section not in cfg:
        click.echo(f"Unknown section: {section}", err=True)
        sys.exit(1)
    existing = cfg[section].get(field)
    if isinstance(existing, int):
        value = int(value)
    cfg[section][field] = value
    cfg_mgr.save(cfg)
    click.echo(f"✅  {key} = {value}")


if __name__ == "__main__":
    cli()
