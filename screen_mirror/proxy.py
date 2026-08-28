"""Proxy URL parsing and timezone hint — same as Account Hub."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlparse

# Operators often paste http//:user:pass@host:port (missing the second slash).
_SCHEME_TYPO = re.compile(r"^(https?)//:", re.I)


def normalize_proxy_endpoint(endpoint: str) -> str:
    raw = (endpoint or "").strip().rstrip("/")
    raw = _SCHEME_TYPO.sub(r"\1://", raw)
    if "://" not in raw:
        raw = "http://" + raw
    return raw


def parse_proxy_url(endpoint: str) -> dict:
    """Split a proxy URL. Usernames may contain DataImpulse geo (`;state.arizona`)."""
    u = urlparse(normalize_proxy_endpoint(endpoint))
    if not u.hostname:
        raise ValueError("proxy endpoint missing host")
    scheme = (u.scheme or "http").lower()
    if scheme not in ("http", "https"):
        scheme = "http"
    port = u.port or (443 if scheme == "https" else 80)
    return {
        "scheme": scheme,
        "host": u.hostname,
        "port": int(port),
        "username": unquote(u.username) if u.username else None,
        "password": unquote(u.password) if u.password else None,
    }


def timezone_for_proxy(endpoint: str | None) -> str | None:
    if not endpoint:
        return None
    user = (parse_proxy_url(endpoint).get("username") or "").lower()
    if "arizona" in user or "phoenix" in user:
        return "America/Phoenix"
    if "__cr.gb" in user or "cr.gb" in user:
        return "Europe/London"
    if "cr.us" in user or "__cr.us" in user:
        return "America/New_York"
    return "America/New_York"
