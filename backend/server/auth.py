"""Compatibility exports for the canonical :mod:`api.auth.auth` adapter."""
from api.auth.auth import (
    _AUTH_COOKIE, _COOKIE_MAX_AGE, _SENSITIVE_PREFIXES, _auth_token,
    _load_or_create_token, current_token, set_auth_cookie,
)

__all__ = [
    "_AUTH_COOKIE", "_COOKIE_MAX_AGE", "_SENSITIVE_PREFIXES", "_auth_token",
    "_load_or_create_token", "current_token", "set_auth_cookie",
]
