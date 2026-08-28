"""Snapshot / restore a frontend login (cookies + origin storage).

Chrome is a new *process* on every publish, but Medium's real session is
``sid`` / ``uid`` (weeks, not minutes). We capture that jar while the login
window is still alive and inject it before the next Chrome hits medium.com.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any
from urllib.parse import urlparse

from screen_mirror.medium import medium_cookie_jar_logged_in

log = logging.getLogger("screen_mirror.cookies")

_SAMESITE = {
    "strict": "Strict",
    "lax": "Lax",
    "none": "None",
    "extended": "Lax",
}


def parse_session_blob(raw: str | dict | None) -> dict | None:
    if isinstance(raw, dict):
        blob = raw
    else:
        text = (raw or "").strip()
        if not text:
            return None
        try:
            blob = json.loads(text)
        except json.JSONDecodeError:
            return None
    if not isinstance(blob, dict):
        return None
    cookies = blob.get("cookies")
    if not isinstance(cookies, list):
        return None
    return blob


def dumps_session_blob(blob: dict) -> str:
    return json.dumps(blob, separators=(",", ":"), ensure_ascii=True)


def session_cookie_count(blob: dict | None) -> int:
    if not blob:
        return 0
    cookies = blob.get("cookies")
    return len(cookies) if isinstance(cookies, list) else 0


def blob_has_medium_login(blob: dict | None) -> bool:
    if not blob:
        return False
    cookies = blob.get("cookies")
    if not isinstance(cookies, list):
        return False
    return medium_cookie_jar_logged_in(cookies)


def _cookie_expires(cookie: dict) -> float | None:
    if cookie.get("session"):
        return None
    raw = cookie.get("expires")
    if raw in (None, "", -1, "-1"):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return value


def cookie_still_valid(cookie: dict, *, now: float | None = None) -> bool:
    exp = _cookie_expires(cookie)
    if exp is None:
        return True
    return exp > (now if now is not None else time.time())


def _cookie_origin_url(domain: str, *, secure: bool) -> str:
    host = (domain or "").lstrip(".")
    scheme = "https" if secure else "http"
    return f"{scheme}://{host}"


def _partition_key(raw: Any) -> dict | str | None:
    if isinstance(raw, dict) and raw.get("topLevelSite"):
        return {
            "topLevelSite": str(raw["topLevelSite"]),
            "hasCrossSiteAncestor": bool(raw.get("hasCrossSiteAncestor")),
        }
    if isinstance(raw, str) and raw.startswith("https://"):
        return raw
    return None


def _cookie_item(
    cookie: dict,
    *,
    now: float | None = None,
    include_partition: bool = False,
) -> dict[str, Any] | None:
    name = str(cookie.get("name") or "")
    value = cookie.get("value")
    domain = str(cookie.get("domain") or "")
    if not name or value is None or not domain:
        return None
    if not cookie_still_valid(cookie, now=now):
        return None
    secure = bool(cookie.get("secure"))
    item: dict[str, Any] = {
        "name": name,
        "value": str(value),
        "path": str(cookie.get("path") or "/"),
        "httpOnly": bool(cookie.get("httpOnly")),
        "secure": secure,
    }
    if name.startswith("__Host-"):
        item["url"] = _cookie_origin_url(domain, secure=True)
        item["secure"] = True
        item["path"] = "/"
    else:
        item["domain"] = domain
    exp = _cookie_expires(cookie)
    if exp is not None:
        item["expires"] = exp
    same = _SAMESITE.get(str(cookie.get("sameSite") or "").lower())
    if same:
        item["sameSite"] = same
    if include_partition:
        partition = _partition_key(cookie.get("partitionKey"))
        if partition is not None:
            item["partitionKey"] = partition
    return item


def playwright_cookies(blob: dict | None, *, now: float | None = None) -> list[dict]:
    out: list[dict] = []
    if not blob:
        return out
    for cookie in blob.get("cookies") or []:
        if not isinstance(cookie, dict):
            continue
        item = _cookie_item(cookie, now=now, include_partition=False)
        if item:
            out.append(item)
    return out


def cdp_set_cookies(blob: dict | None, *, now: float | None = None) -> list[dict]:
    out: list[dict] = []
    if not blob:
        return out
    for cookie in blob.get("cookies") or []:
        if not isinstance(cookie, dict):
            continue
        item = _cookie_item(cookie, now=now, include_partition=True)
        if item:
            out.append(item)
    return out


def apply_session_blob_cdp(execute_cdp, blob: dict | None) -> int:
    """Inject the snapshot before the first navigation. Returns cookies applied."""
    cookies = cdp_set_cookies(blob)
    if not cookies or execute_cdp is None:
        return 0
    try:
        execute_cdp("Network.enable", {})
    except Exception:
        pass
    try:
        execute_cdp("Network.setCookies", {"cookies": cookies})
        return len(cookies)
    except Exception as exc:
        log.warning("Network.setCookies failed (%s); trying per-cookie", exc)
    applied = 0
    for cookie in cookies:
        try:
            execute_cdp("Network.setCookie", cookie)
            applied += 1
        except Exception:
            log.debug(
                "setCookie failed name=%s domain=%s",
                cookie.get("name"), cookie.get("domain") or cookie.get("url"),
            )
    return applied


def _origin_of(url: str) -> str | None:
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


async def _storage_for_page(page) -> dict | None:
    url = ""
    try:
        url = page.url or ""
    except Exception:
        return None
    origin = _origin_of(url)
    if not origin:
        return None
    try:
        local = await page.evaluate("() => Object.entries(localStorage || {})")
    except Exception:
        local = []
    try:
        session = await page.evaluate("() => Object.entries(sessionStorage || {})")
    except Exception:
        session = []
    pairs_local = [list(p) for p in (local or []) if isinstance(p, (list, tuple)) and len(p) == 2]
    pairs_session = [list(p) for p in (session or []) if isinstance(p, (list, tuple)) and len(p) == 2]
    if not pairs_local and not pairs_session:
        return None
    return {
        "origin": origin,
        "localStorage": pairs_local,
        "sessionStorage": pairs_session,
    }


async def live_cookie_jar(page=None, uc=None) -> list[dict]:
    """Every cookie Chrome knows, not just the current tab's domain."""
    cookies: list[dict] = []
    if page is not None:
        try:
            context = getattr(page, "context", None)
            if context is not None:
                cdp = await context.new_cdp_session(page)
                try:
                    await cdp.send("Network.enable")
                except Exception:
                    pass
                jar = await cdp.send("Network.getAllCookies")
                cookies = list((jar or {}).get("cookies") or [])
                try:
                    await cdp.detach()
                except Exception:
                    pass
        except Exception:
            log.warning("browser session cookie dump via CDP failed")
    if cookies:
        return cookies
    if uc is None:
        return []
    try:
        cookies = list(await asyncio.to_thread(uc.call, "all_cookies") or [])
    except Exception:
        try:
            cookies = list(await asyncio.to_thread(uc.call, "cookies") or [])
        except Exception:
            log.warning("browser session cookie dump via Chrome failed")
            return []
    return cookies


async def capture_browser_session(page=None, uc=None) -> dict | None:
    """All cookies in the jar, plus storage on open http(s) tabs."""
    cookies = await live_cookie_jar(page=page, uc=uc)
    origins: list[dict] = []
    user_agent = ""
    if page is not None:
        try:
            user_agent = await page.evaluate("() => navigator.userAgent") or ""
        except Exception:
            user_agent = ""
        pages = []
        try:
            pages = list(getattr(getattr(page, "context", None), "pages", None) or [page])
        except Exception:
            pages = [page]
        seen = set()
        for tab in pages:
            row = await _storage_for_page(tab)
            if not row or row["origin"] in seen:
                continue
            seen.add(row["origin"])
            origins.append(row)
    if not cookies:
        return None
    blob = {
        "v": 1,
        "captured_at": time.time(),
        "user_agent": user_agent,
        "cookies": cookies,
        "origins": origins,
    }
    log.info(
        "browser session captured cookies=%s origins=%s medium_login=%s",
        session_cookie_count(blob),
        len(origins),
        blob_has_medium_login(blob),
    )
    return blob


def _storage_init_script(blob: dict) -> str | None:
    origins = blob.get("origins") or []
    if not origins:
        return None
    return (
        "(() => { const byOrigin = %s; const row = byOrigin[location.origin]; "
        "if (!row) return; try { for (const [k, v] of (row.localStorage || [])) "
        "localStorage.setItem(k, v); } catch (e) {} "
        "try { for (const [k, v] of (row.sessionStorage || [])) "
        "sessionStorage.setItem(k, v); } catch (e) {} })();"
        % json.dumps({
            str(o.get("origin")): {
                "localStorage": o.get("localStorage") or [],
                "sessionStorage": o.get("sessionStorage") or [],
            }
            for o in origins
            if isinstance(o, dict) and o.get("origin")
        })
    )


async def restore_browser_session(page, blob: dict | None) -> int:
    """Inject cookies (and storage on next navigation). Returns cookies applied."""
    parsed = parse_session_blob(blob)
    cookies = playwright_cookies(parsed)
    if not cookies or page is None:
        return 0
    context = getattr(page, "context", None)
    if context is None:
        return 0
    await context.add_cookies(cookies)
    script = _storage_init_script(parsed or {})
    if script:
        try:
            await context.add_init_script(script)
        except Exception:
            pass
        try:
            await page.evaluate(script)
        except Exception:
            pass
    log.info("browser session restored cookies=%s", len(cookies))
    return len(cookies)
