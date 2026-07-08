"""
connector/web — Flask web UI module.

This package provides the Flask app factory and related utilities.
"""
import logging
from pathlib import Path

from flask import Flask

from connector.security import generate_secret
from connector.web.auth import login_required
from connector.web.routes import register_routes

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
LOG_DIR = BASE_DIR / "logs"


def create_app(cfg: dict) -> Flask:
    """
    Create and configure the Flask application.

    Args:
        cfg: Application configuration dict

    Returns:
        Configured Flask app instance
    """
    app = Flask(
        __name__,
        template_folder=str(TEMPLATE_DIR),
        static_folder=str(STATIC_DIR)
    )

    web_cfg = cfg.get("web", {})
    secret = web_cfg.get("secret_key") or generate_secret()
    app.secret_key = secret

    # Inject cfg into app context so routes can access it
    app.config["BIOMETRIC_CFG"] = cfg

    # Register all routes
    register_routes(app, cfg)

    return app


__all__ = ["create_app", "login_required"]
