"""
connector/security.py — HMAC signing and webhook verification.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets


def sign(message: str, secret: str) -> str:
    """Return an HMAC-SHA256 hex digest."""
    return hmac.new(
        secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify(message: str, secret: str, signature: str) -> bool:
    """Constant-time comparison to prevent timing attacks."""
    expected = sign(message, secret)
    return hmac.compare_digest(expected, signature)


def generate_secret(length: int = 32) -> str:
    """Generate a URL-safe random secret."""
    return secrets.token_urlsafe(length)
