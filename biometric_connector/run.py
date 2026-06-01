#!/usr/bin/env python3
"""
run.py — Entry point.

Usage:
    python run.py              # start the service
    python run.py setup        # first-run wizard
    python run.py sync         # one-shot sync
    python run.py status       # DB stats
    python run.py test         # connectivity test
    python run.py config show  # view config
    python run.py config set device.ip 192.168.1.100
"""
import sys
from pathlib import Path

# Make sure imports resolve correctly regardless of CWD
sys.path.insert(0, str(Path(__file__).parent))

from connector.cli import cli

if __name__ == "__main__":
    cli(standalone_mode=True)
