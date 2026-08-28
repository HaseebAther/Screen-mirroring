"""Medium session cookies — distinguish anonymous vs signed-in.

Medium always sets a ``uid`` cookie. Logged-out visitors get ``lo_<hex>``.
A real account uid never uses that prefix. Hub used to treat any non-signin
URL as logged in, so Relogin done could mark Ready while still anonymous.
"""

from __future__ import annotations

from typing import Any


def medium_url_is_auth_flow(url: str | None) -> bool:
    """True for Medium sign-in, callback, or sign-out — not a logged-in page.

    Opening /m/signin while cookies are still valid makes Medium hit
    /m/signout/<token>. If that CONNECT dies, Chrome shows ERR_TUNNEL on
    the sign-out URL (looks like a proxy bug; the session is already dying).
    """
    raw = (url or "").strip().lower()
    if not raw:
        return False
    if "chrome-error:" in raw or "chromewebdata" in raw:
        return False
    path = raw.split("?", 1)[0]
    if "/m/signout" in path or "/m/signin" in path or "/m/login" in path:
        return True
    if "/m/callback" in path:
        return True
    if path.rstrip("/").endswith("/signin") or "/signin/" in path:
        return True
    if "accounts.google.com" in raw and "signin" in raw:
        return True
    return False


def medium_uid_is_logged_in(uid: str | None) -> bool:
    value = (uid or "").strip()
    return bool(value) and not value.lower().startswith("lo_")


def medium_cookie_jar_logged_in(cookies: list[dict[str, Any]] | None) -> bool:
    for cookie in cookies or []:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "")
        domain = str(cookie.get("domain") or "")
        if name != "uid" or "medium.com" not in domain:
            continue
        return medium_uid_is_logged_in(str(cookie.get("value") or ""))
    return False


async def medium_page_logged_in(page: Any) -> bool | None:
    """True/False from live cookies; None if the jar cannot be read."""
    if page is None:
        return None
    try:
        context = getattr(page, "context", None)
        if context is None:
            return None
        cdp = await context.new_cdp_session(page)
        jar = await cdp.send("Network.getAllCookies")
        return medium_cookie_jar_logged_in(list((jar or {}).get("cookies") or []))
    except Exception:
        return None
