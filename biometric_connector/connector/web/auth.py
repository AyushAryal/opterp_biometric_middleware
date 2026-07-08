"""
connector/web/auth.py — Authentication decorators and helpers.
"""
from functools import wraps
from flask import redirect, session, url_for


def login_required(f):
    """Decorator to require login for a route."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated
