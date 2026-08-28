"""Interactive remote Chrome — same pattern as Hub live login.

Chrome runs on the server (profile + optional proxy). The operator sees it as
a live panel: click, type, scroll.

UC Chrome opens first so Cloudflare is not stuck on verifying. After that we
attach Playwright over CDP and stream Page.startScreencast — that is what
feels like a real Chrome window. Playwright *launch* is what used to trip CF.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Callable

from screen_mirror.cookies import blob_has_medium_login, capture_browser_session
from screen_mirror.launch import LOGIN_URLS, clear_stale_profile_locks
from screen_mirror.medium import medium_cookie_jar_logged_in, medium_page_logged_in

log = logging.getLogger("screen_mirror.session")

VIEW_W = 1280
VIEW_H = 800
FRAME_INTERVAL_S = 1 / 12
JPEG_QUALITY = 80

PLATFORM_MEDIUM = "medium"
PLATFORM_LINKEDIN = "linkedin"


def map_click(nx: float, ny: float, width: int = VIEW_W, height: int = VIEW_H) -> tuple[int, int]:
    x = max(0, min(width - 1, int(float(nx) * width)))
    y = max(0, min(height - 1, int(float(ny) * height)))
    return x, y


def _png_to_jpeg(png: bytes, quality: int = JPEG_QUALITY) -> bytes:
    from PIL import Image
    img = Image.open(io.BytesIO(png)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def _key_combo(msg: dict) -> str | None:
    key = str(msg.get("key") or "")
    if not key:
        return None
    mods: list[str] = []
    if msg.get("ctrl"):
        mods.append("Control")
    if msg.get("alt"):
        mods.append("Alt")
    if msg.get("meta"):
        mods.append("Meta")
    if msg.get("shift") and len(key) != 1:
        mods.append("Shift")
    if len(key) == 1 and not mods:
        return None
    return "+".join(mods + [key])


@dataclass
class MirrorConfig:
    """Everything needed to open a mirrored Chrome — no Hub DB."""

    session_id: str
    start_url: str
    profile_path: str
    proxy: str | None = None
    platform: str = ""
    width: int = VIEW_W
    height: int = VIEW_H
    session_blob: dict | None = None
    on_logged_in: Callable[[bool], Any] | None = None


@dataclass
class MirrorSession:
    session_id: str
    platform: str
    page: Any = None
    context: Any = None
    uc: Any = None
    _pw: Any = None
    _browser: Any = None
    _cdp: Any = None
    _frames: asyncio.Queue | None = None
    _logged_in_saved: bool = False
    _operator_done: bool = False
    _last_url: str = ""
    _medium_callback_since: float | None = None
    _medium_callback_reloads: int = 0
    captured_blob: dict | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)

    def url(self) -> str:
        if self._last_url:
            return self._last_url
        if self.uc is not None:
            try:
                return str(self.uc.call("url") or "")
            except Exception:
                return ""
        try:
            return self.page.url if self.page else ""
        except Exception:
            return ""

    def looks_logged_in(self, url: str | None = None) -> bool:
        """URL-only heuristic. Medium also needs prove_medium_authenticated()."""
        url = (url if url is not None else self.url() or "").lower()
        if self.platform == PLATFORM_MEDIUM:
            if "/m/callback" in url or "/m/signin" in url or "/m/login" in url:
                return False
            return "medium.com" in url and "signin" not in url
        if self.platform == PLATFORM_LINKEDIN:
            return "linkedin.com" in url and "/login" not in url and "/checkpoint" not in url
        return False

    async def prove_medium_authenticated(self) -> bool:
        """True only when Medium ``uid`` is a real account (not anonymous ``lo_…``)."""
        if self.platform != PLATFORM_MEDIUM:
            return True
        if self.page is not None:
            try:
                if getattr(self.page, "is_closed", lambda: False)():
                    pass
                else:
                    proven = await medium_page_logged_in(self.page)
                    if proven is not None:
                        return proven
            except Exception:
                pass
        if self.uc is not None:
            try:
                cookies = await asyncio.to_thread(self.uc.call, "cookies")
                return medium_cookie_jar_logged_in(list(cookies or []))
            except Exception:
                return False
        return False

    async def nudge_stuck_medium_callback(self, url: str | None = None) -> str | None:
        """Unstick Medium email magic-link callback pages that hang on the logo.

        Email ``/m/callback/email?token=…`` often never redirects (prefetch burns
        the token, or the SPA stalls). Reload once, then leave for medium.com so
        cookies — if any — can take effect.
        """
        if self.platform != PLATFORM_MEDIUM or self._operator_done or self.stop.is_set():
            return None
        raw = (url if url is not None else self.url() or "")
        low = raw.lower()
        if "/m/callback" not in low:
            self._medium_callback_since = None
            self._medium_callback_reloads = 0
            return None

        now = asyncio.get_running_loop().time()
        if self._medium_callback_since is None:
            self._medium_callback_since = now
            return "Finishing Medium email login…"

        waited = now - self._medium_callback_since
        if waited < 6:
            return "Finishing Medium email login…"

        try:
            if self.page is not None and not getattr(self.page, "is_closed", lambda: True)():
                if self._medium_callback_reloads < 1:
                    self._medium_callback_reloads = 1
                    self._medium_callback_since = now
                    await self.page.reload(wait_until="domcontentloaded", timeout=25_000)
                    return "Medium callback stalled — reloading once…"
                await self.page.goto(
                    "https://medium.com/",
                    wait_until="domcontentloaded",
                    timeout=30_000,
                )
                self._medium_callback_since = None
                if await self.prove_medium_authenticated():
                    return "Signed in after email callback."
                return (
                    "Email link did not finish login (token may be used or expired). "
                    "Prefer Sign in with Google in this window, or request a fresh "
                    "email link and open it here — do not open it on your phone/PC."
                )
            if self.uc is not None:
                if self._medium_callback_reloads < 1:
                    self._medium_callback_reloads = 1
                    self._medium_callback_since = now
                    await asyncio.to_thread(self.uc.call, "open", raw)
                    return "Medium callback stalled — reloading once…"
                await asyncio.to_thread(self.uc.call, "open", "https://medium.com/")
                self._medium_callback_since = None
                if await self.prove_medium_authenticated():
                    return "Signed in after email callback."
                return (
                    "Email link did not finish login. Prefer Sign in with Google "
                    "in this window."
                )
        except Exception as exc:
            log.warning("medium callback nudge failed: %s", exc)
            return "Medium email callback is stuck — try Sign in with Google."
        return "Finishing Medium email login…"

    async def handle(self, msg: dict) -> None:
        if self.page is not None:
            await self._handle_page(msg)
            return
        if self.uc is not None:
            await self._handle_uc(msg)
            return

    async def _handle_page(self, msg: dict) -> None:
        if not self.page or self.page.is_closed():
            return
        kind = msg.get("t")
        button = msg.get("button") or "left"
        if kind in ("click", "down", "up", "move"):
            x, y = map_click(msg.get("x") or 0, msg.get("y") or 0)
            if kind == "move":
                await self.page.mouse.move(x, y)
            elif kind == "down":
                await self.page.mouse.move(x, y)
                await self.page.mouse.down(button=button)
            elif kind == "up":
                await self.page.mouse.up(button=button)
                if msg.get("dbl"):
                    await self.page.mouse.click(x, y, button=button, click_count=2)
            else:
                count = 2 if msg.get("dbl") else 1
                await self.page.mouse.click(x, y, button=button, click_count=count)
        elif kind == "wheel":
            await self.page.mouse.wheel(int(msg.get("dx") or 0), int(msg.get("dy") or 0))
        elif kind == "key":
            await _press(self.page, msg)
        elif kind == "type":
            text = str(msg.get("text") or "")
            if text:
                await self.page.keyboard.type(text, delay=8)

    async def _handle_uc(self, msg: dict) -> None:
        kind = msg.get("t")
        if kind == "click":
            x, y = map_click(msg.get("x") or 0, msg.get("y") or 0)
            button = msg.get("button") or "left"
            count = 2 if msg.get("dbl") else 1
            await asyncio.to_thread(self.uc.call, "click", x, y, button, count)
        elif kind == "wheel":
            await asyncio.to_thread(
                self.uc.call, "wheel", int(msg.get("dx") or 0), int(msg.get("dy") or 0),
            )
        elif kind == "key":
            combo = _key_combo(msg)
            raw = str(msg.get("key") or "")
            if combo:
                await asyncio.to_thread(self.uc.call, "press", combo)
            elif raw:
                await asyncio.to_thread(self.uc.call, "type", raw)
        elif kind == "type":
            text = str(msg.get("text") or "")
            if text:
                await asyncio.to_thread(self.uc.call, "type", text)
        elif kind in ("down", "up", "move"):
            x, y = map_click(msg.get("x") or 0, msg.get("y") or 0)
            await asyncio.to_thread(self.uc.call, kind, x, y, msg.get("button") or "left")

    async def start_screencast(self) -> None:
        if self.page is None:
            return
        self._frames = asyncio.Queue(maxsize=2)
        cdp = await self.page.context.new_cdp_session(self.page)
        self._cdp = cdp
        await cdp.send("Page.enable")
        await cdp.send(
            "Page.startScreencast",
            {
                "format": "jpeg",
                "quality": JPEG_QUALITY,
                "maxWidth": VIEW_W,
                "maxHeight": VIEW_H,
                "everyNthFrame": 1,
            },
        )

        async def _on_frame(params: dict) -> None:
            sid = params.get("sessionId")
            data = params.get("data") or ""
            meta = params.get("metadata") if isinstance(params.get("metadata"), dict) else {}
            url = str(meta.get("url") or "")
            if data and self._frames is not None:
                if self._frames.full():
                    try:
                        self._frames.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    self._frames.put_nowait((data, url))
                except asyncio.QueueFull:
                    pass
            if sid is not None and self._cdp is not None:
                try:
                    await self._cdp.send("Page.screencastFrameAck", {"sessionId": sid})
                except Exception:
                    pass

        cdp.on("Page.screencastFrame", lambda params: asyncio.create_task(_on_frame(params)))

    async def pull_frame(self) -> tuple[bytes, str]:
        b64, url = await self.pull_frame_b64()
        return base64.b64decode(b64), url

    async def pull_frame_b64(self) -> tuple[str, str]:
        if self._cdp is not None and self._frames is not None:
            b64, url = await asyncio.wait_for(self._frames.get(), timeout=4)
            if url:
                self._last_url = url
            elif self.page is not None:
                try:
                    self._last_url = self.page.url or self._last_url
                except Exception:
                    pass
            return b64, self._last_url
        jpeg, url = await self.screenshot_jpeg()
        return base64.b64encode(jpeg).decode("ascii"), url

    async def screenshot_jpeg(self) -> tuple[bytes, str]:
        if self.uc is not None:
            try:
                b64, url = await asyncio.to_thread(self.uc.call, "jpeg_frame")
                self._last_url = str(url or "")
                return base64.b64decode(b64), self._last_url
            except Exception:
                png, url = await asyncio.to_thread(self.uc.call, "screenshot_frame")
                self._last_url = str(url or "")
                return _png_to_jpeg(png), self._last_url
        if not self.page or self.page.is_closed():
            raise RuntimeError("login browser is not open")
        jpeg = await self.page.screenshot(type="jpeg", quality=JPEG_QUALITY, full_page=False)
        self._last_url = self.page.url or ""
        return jpeg, self._last_url

    async def close(self) -> None:
        self.stop.set()
        if self._cdp is not None:
            try:
                await self._cdp.send("Page.stopScreencast")
            except Exception:
                pass
            self._cdp = None
        if self._operator_done:
            try:
                if self.page is not None and not getattr(self.page, "is_closed", lambda: True)():
                    await self.page.wait_for_timeout(2500)
                else:
                    await asyncio.sleep(2.0)
            except Exception:
                await asyncio.sleep(2.0)
        self.page = None
        self.context = None
        self._browser = None
        uc = self.uc
        self.uc = None
        if uc is not None:
            try:
                await asyncio.to_thread(uc.stop)
            except Exception:
                pass
        if self._pw:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self._pw = None


_sessions: dict[str, MirrorSession] = {}
_lock = asyncio.Lock()
_pending: dict[str, MirrorConfig] = {}


async def _press(page, msg: dict) -> None:
    key = str(msg.get("key") or "")
    if not key:
        return
    combo = _key_combo(msg)
    if combo:
        try:
            await page.keyboard.press(combo)
            return
        except Exception:
            pass
    if len(key) == 1:
        await page.keyboard.type(key, delay=0)
        return
    try:
        await page.keyboard.press(key)
    except Exception:
        await page.keyboard.type(key, delay=0)


def register_config(cfg: MirrorConfig) -> None:
    """Remember how to start Chrome for this session_id before the WS connects."""
    _pending[cfg.session_id] = cfg


async def get_session(session_id: str) -> MirrorSession | None:
    return _sessions.get(session_id)


async def freeze_session(session_id: str) -> None:
    """Operator clicked Relogin done — stop flag writes before Chrome dies."""
    session = _sessions.get(session_id)
    if session is None:
        return
    session._operator_done = True
    session._logged_in_saved = True
    session.stop.set()


async def persist_live_session(session_id: str) -> dict | None:
    """Snapshot cookies while Chrome is still alive."""
    session = _sessions.get(session_id)
    if session is None:
        log.warning("session capture skipped — no live chrome id=%s", session_id)
        return None
    try:
        blob = await capture_browser_session(page=session.page, uc=session.uc)
    except Exception:
        log.exception("session capture failed id=%s", session_id)
        return None
    if not blob:
        log.warning("session capture empty id=%s", session_id)
        return None
    if session.platform == PLATFORM_MEDIUM and not blob_has_medium_login(blob):
        log.warning("session capture missing Medium uid id=%s", session_id)
        return None
    session.captured_blob = blob
    return blob


async def stop_session(session_id: str, *, flush: bool = True) -> None:
    async with _lock:
        session = _sessions.pop(session_id, None)
    if session:
        session._operator_done = bool(flush)
        session._logged_in_saved = True
        await session.close()


async def start_session(cfg: MirrorConfig) -> MirrorSession:
    session_id = cfg.session_id
    async with _lock:
        existing = _sessions.get(session_id)
        uc_alive = bool(
            existing
            and existing.uc is not None
            and getattr(existing.uc, "_thread", None)
            and existing.uc._thread.is_alive()
        )
        if uc_alive:
            return existing
        if existing and existing.page and not getattr(existing.page, "is_closed", lambda: True)():
            return existing
        if existing:
            await existing.close()
            _sessions.pop(session_id, None)

        platform = (cfg.platform or "").strip().lower()
        start_url = cfg.start_url or LOGIN_URLS.get(platform) or cfg.start_url
        if not start_url:
            raise ValueError("start_url is required")
        profile_path = cfg.profile_path
        os.makedirs(profile_path, exist_ok=True)
        clear_stale_profile_locks(profile_path)
        from screen_mirror.display import ensure_xvfb
        display = ensure_xvfb()
        log.info("live login session=%s display=%s engine=uc", session_id, display)

        from screen_mirror.uc_chrome import UcChrome, attach_playwright

        uc = UcChrome()
        await asyncio.to_thread(
            uc.start,
            profile_path=profile_path,
            endpoint=cfg.proxy,
            start_url=start_url,
            width=cfg.width,
            height=cfg.height,
            session_blob=cfg.session_blob,
        )
        session = MirrorSession(
            session_id=session_id,
            platform=platform,
            uc=uc,
        )
        try:
            pw, browser, page = await attach_playwright(uc)
            try:
                await page.set_viewport_size({"width": cfg.width, "height": cfg.height})
            except Exception:
                pass
            session._pw = pw
            session._browser = browser
            session.page = page
            session.context = page.context
            await session.start_screencast()
            log.info(
                "live login session=%s display=%s engine=uc+screencast debugger=%s",
                session_id, display, uc.debugger,
            )
        except Exception:
            log.exception(
                "live login CDP attach failed session=%s; screenshot fallback",
                session_id,
            )
        _sessions[session_id] = session
        return session


def frame_payload(
    session: MirrorSession,
    jpeg: bytes | None = None,
    url: str | None = None,
    b64: str | None = None,
    logged_in: bool | None = None,
) -> dict:
    page_url = url if url is not None else session.url()
    if b64 is None:
        if jpeg is None:
            raise ValueError("frame needs jpeg bytes or b64")
        b64 = base64.b64encode(jpeg).decode("ascii")
    if logged_in is None:
        logged_in = session.looks_logged_in(page_url)
    return {
        "t": "frame",
        "b64": b64,
        "w": VIEW_W,
        "h": VIEW_H,
        "url": page_url,
        "logged_in": bool(logged_in),
    }
