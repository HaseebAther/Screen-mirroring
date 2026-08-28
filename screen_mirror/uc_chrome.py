"""LinkedIn/Medium Chrome: SeleniumBase UC, same method as AuthBot.

Playwright+CDP on Medium/LinkedIn with a proxy is what leaves Cloudflare
on 'verifying'. AuthBot already solves Turnstile with uc=True and
uc_open_with_reconnect. Hub login and publish must use that first hop.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any

from screen_mirror.launch import (
    CHROME_LAUNCH_ARGS,
    clear_stale_profile_locks,
    prepare_display,
)
from screen_mirror.proxy import timezone_for_proxy
from screen_mirror.proxy_tunnel import LocalAuthProxy, start_chrome_proxy

log = logging.getLogger("screen_mirror.uc_chrome")


def _free_loopback_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


_CHROMIUM_ARG = (
    "--disable-component-update,--disable-background-networking,"
    "--disable-sync,--disable-domain-reliability,--no-pings,"
    "--safebrowsing-disable-auto-update,--disable-client-side-phishing-detection,"
    "--disable-breakpad,--no-first-run,--no-default-browser-check,"
    + ",".join(CHROME_LAUNCH_ARGS)
)


def sb_kwargs(
    *,
    profile_path: str,
    proxy: str | None,
    width: int = 1400,
    height: int = 900,
) -> dict[str, Any]:
    """`proxy` must be host:port with no user:pass. Chrome cannot prompt on a server."""
    port = _free_loopback_port()
    kw: dict[str, Any] = {
        "test": True,
        "page_load_strategy": "eager",
        "uc": True,
        "headless": False,
        "headed": True,
        "xvfb": False,
        "locale": "en",
        "user_data_dir": str(profile_path),
        "window_size": f"{width},{height}",
        "chromium_arg": (
            _CHROMIUM_ARG
            + f",--remote-debugging-host=127.0.0.1,--remote-debugging-port={port}"
        ),
    }
    if proxy:
        kw["proxy"] = proxy
    return kw


def _debug_addr(sb, profile_path: str) -> str | None:
    try:
        caps = sb.driver.capabilities or {}
        addr = (caps.get("goog:chromeOptions") or {}).get("debuggerAddress")
        if addr:
            return str(addr)
    except Exception:
        pass
    port_file = Path(profile_path) / "DevToolsActivePort"
    try:
        port = port_file.read_text(encoding="utf-8").splitlines()[0].strip()
        if port.isdigit():
            return f"127.0.0.1:{port}"
    except Exception:
        pass
    return None


def _looks_like_cloudflare(sb) -> bool:
    try:
        title = (sb.get_title() or "").lower()
        url = (sb.get_current_url() or "").lower()
    except Exception:
        return False
    if "just a moment" in title or "attention required" in title:
        return True
    if "challenges.cloudflare" in url:
        return True
    try:
        body = (sb.get_page_source() or "")[:4000].lower()
    except Exception:
        body = ""
    return "verify you are human" in body or "checking your browser" in body


def _page_has_content(sb) -> bool:
    try:
        src = sb.get_page_source() or ""
    except Exception:
        return False
    return len(src) >= 2000


def _open_through_cf(sb, url: str) -> None:
    """Open URL with UC reconnect, then wait until CF is gone and the page exists.

    Medium through DataImpulse often stays a 40-byte blank document for 10–20s
    after reconnect. Returning then makes the login popup look frozen.
    """
    sb.uc_open_with_reconnect(url, 4)
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if _looks_like_cloudflare(sb):
            try:
                sb.uc_gui_click_captcha()
            except Exception:
                pass
            sb.sleep(1.2)
            continue
        if _page_has_content(sb):
            return
        sb.sleep(0.8)
    if _looks_like_cloudflare(sb):
        sb.uc_open_with_reconnect(url, 3)
        try:
            sb.uc_gui_click_captcha()
        except Exception:
            pass


class UcChrome:
    """Keeps one UC Chrome alive on a worker thread until stop()."""

    def __init__(self) -> None:
        self._jobs: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: str | None = None
        self.debugger: str | None = None
        self.timezone: str | None = None
        self._tunnel: LocalAuthProxy | None = None
        self._session_blob: dict | None = None

    def start(
        self,
        *,
        profile_path: str,
        endpoint: str | None,
        start_url: str,
        width: int = 1400,
        height: int = 900,
        timeout_s: float = 120,
        session_blob: dict | None = None,
    ) -> None:
        Path(profile_path).mkdir(parents=True, exist_ok=True)
        clear_stale_profile_locks(profile_path)
        prepare_display()
        self.timezone = timezone_for_proxy(endpoint)
        self._session_blob = session_blob
        self._thread = threading.Thread(
            target=self._run,
            kwargs={
                "profile_path": profile_path,
                "endpoint": endpoint,
                "start_url": start_url,
                "width": width,
                "height": height,
            },
            daemon=True,
            name="sm-uc-chrome",
        )
        self._thread.start()
        if not self._ready.wait(timeout_s):
            self.stop()
            raise TimeoutError(
                "Undetected Chrome did not open in time. "
                "Leftover Chrome on this profile (or debug port 9222) is the usual cause."
            )
        if self.error:
            raise RuntimeError(self.error)

    def stop(self) -> None:
        self._stop.set()
        try:
            self._jobs.put_nowait(("stop", (), None))
        except Exception:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=15)
        tunnel = self._tunnel
        self._tunnel = None
        if tunnel is not None:
            try:
                tunnel.stop()
            except Exception:
                pass

    def call(self, op: str, *args: Any, timeout: float = 60) -> Any:
        box: queue.Queue = queue.Queue(maxsize=1)
        self._jobs.put((op, args, box))
        ok, val = box.get(timeout=timeout)
        if not ok:
            raise RuntimeError(val)
        return val

    def _run(
        self,
        *,
        profile_path: str,
        endpoint: str | None,
        start_url: str,
        width: int,
        height: int,
    ) -> None:
        from seleniumbase import SB

        Path(profile_path).mkdir(parents=True, exist_ok=True)
        tunnel = None
        try:
            tunnel, proxy = start_chrome_proxy(endpoint)
            self._tunnel = tunnel
            kw = sb_kwargs(
                profile_path=profile_path, proxy=proxy, width=width, height=height,
            )
            with SB(**kw) as sb:
                try:
                    if self.timezone:
                        sb.execute_cdp_cmd(
                            "Emulation.setTimezoneOverride",
                            {"timezoneId": self.timezone},
                        )
                except Exception:
                    pass
                blob = self._session_blob
                if blob:
                    try:
                        from screen_mirror.cookies import apply_session_blob_cdp
                        n = apply_session_blob_cdp(sb.execute_cdp_cmd, blob)
                        log.info("uc restored session cookies=%s before navigate", n)
                    except Exception:
                        log.exception("uc session cookie restore failed")
                if start_url:
                    _open_through_cf(sb, start_url)
                for _ in range(20):
                    self.debugger = _debug_addr(sb, profile_path)
                    if self.debugger:
                        break
                    sb.sleep(0.25)
                self._ready.set()
                while not self._stop.is_set():
                    try:
                        op, args, box = self._jobs.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    if op == "stop":
                        break
                    try:
                        val = self._dispatch(sb, op, args)
                        if box is not None:
                            box.put((True, val))
                    except Exception as exc:
                        if box is not None:
                            box.put((False, str(exc)))
        except Exception as exc:
            log.exception("UC Chrome failed")
            self.error = str(exc)
            self._ready.set()
        finally:
            self._tunnel = None
            if tunnel is not None:
                try:
                    tunnel.stop()
                except Exception:
                    pass

    def _dispatch(self, sb, op: str, args: tuple) -> Any:
        if op == "url":
            return sb.get_current_url()
        if op == "title":
            return sb.get_title()
        if op == "source":
            return sb.get_page_source()
        if op == "cookies":
            return list(sb.driver.get_cookies() or [])
        if op == "all_cookies":
            try:
                jar = sb.execute_cdp_cmd("Network.getAllCookies", {}) or {}
                return list(jar.get("cookies") or [])
            except Exception:
                return list(sb.driver.get_cookies() or [])
        if op == "screenshot":
            return sb.driver.get_screenshot_as_png()
        if op == "screenshot_frame":
            return sb.driver.get_screenshot_as_png(), sb.get_current_url()
        if op == "jpeg_frame":
            blob = sb.execute_cdp_cmd(
                "Page.captureScreenshot",
                {"format": "jpeg", "quality": 80},
            ) or {}
            return blob.get("data") or "", sb.get_current_url()
        if op in ("click", "down", "up", "move"):
            x = int(args[0] if args else 0)
            y = int(args[1] if len(args) > 1 else 0)
            button = str(args[2] if len(args) > 2 else "left") or "left"
            count = max(1, int(args[3] if len(args) > 3 else 1))
            btn = "right" if button == "right" else "left"
            kinds = {
                "move": ["mouseMoved"],
                "down": ["mouseMoved", "mousePressed"],
                "up": ["mouseReleased"],
                "click": ["mousePressed", "mouseReleased"],
            }
            events = kinds.get(op) or ["mousePressed", "mouseReleased"]
            repeats = count if op == "click" else 1
            for _ in range(repeats):
                for ev in events:
                    sb.execute_cdp_cmd(
                        "Input.dispatchMouseEvent",
                        {"type": ev, "x": x, "y": y, "button": btn, "clickCount": 1},
                    )
            return None
        if op == "wheel":
            sb.execute_script(
                "window.scrollBy(arguments[0], arguments[1]);",
                int(args[0] or 0), int(args[1] or 0),
            )
            return None
        if op == "type":
            from selenium.webdriver.common.action_chains import ActionChains
            ActionChains(sb.driver).send_keys(args[0]).perform()
            return None
        if op == "key":
            from selenium.webdriver.common.action_chains import ActionChains
            from selenium.webdriver.common.keys import Keys
            name = str(args[0] or "ENTER")
            key = getattr(Keys, name.upper().replace("ARROW", "ARROW_"), None) or name
            ActionChains(sb.driver).send_keys(key).perform()
            return None
        if op == "press":
            from selenium.webdriver.common.action_chains import ActionChains
            from selenium.webdriver.common.keys import Keys
            combo = str(args[0] or "")
            mapping = {
                "CONTROL": Keys.CONTROL, "ALT": Keys.ALT, "META": Keys.META,
                "SHIFT": Keys.SHIFT, "ENTER": Keys.ENTER, "TAB": Keys.TAB,
                "BACKSPACE": Keys.BACKSPACE, "ESCAPE": Keys.ESCAPE,
                "ARROWLEFT": Keys.ARROW_LEFT, "ARROWRIGHT": Keys.ARROW_RIGHT,
                "ARROWUP": Keys.ARROW_UP, "ARROWDOWN": Keys.ARROW_DOWN,
                "DELETE": Keys.DELETE, "HOME": Keys.HOME, "END": Keys.END,
            }
            parts = [p for p in combo.split("+") if p]
            if not parts:
                return None
            actions = ActionChains(sb.driver)
            mods = []
            for part in parts[:-1]:
                key = mapping.get(part.upper().replace("-", ""))
                if key:
                    actions.key_down(key)
                    mods.append(key)
            last = parts[-1]
            last_key = mapping.get(last.upper().replace("-", "")) or last
            actions.send_keys(last_key)
            for key in reversed(mods):
                actions.key_up(key)
            actions.perform()
            return None
        if op == "open":
            _open_through_cf(sb, args[0])
            self.debugger = _debug_addr(sb, args[1] if len(args) > 1 else "")
            return sb.get_current_url()
        if op == "eval":
            return sb.execute_script(args[0])
        raise ValueError(f"unknown uc op {op}")


async def attach_playwright(uc: UcChrome):
    """Attach to the UC Chrome after Cloudflare already passed."""
    from screen_mirror.stealth import async_playwright

    if not uc.debugger:
        raise RuntimeError("Undetected Chrome has no debugger address")
    pw = await async_playwright().start()
    browser = await pw.chromium.connect_over_cdp("http://" + str(uc.debugger))
    context = browser.contexts[0] if browser.contexts else None
    if context is None:
        await pw.stop()
        raise RuntimeError("Undetected Chrome has no window")
    page = context.pages[0] if context.pages else await context.new_page()
    return pw, browser, page


async def open_uc_attached(
    *,
    profile_path: str,
    endpoint: str | None,
    start_url: str,
    width: int = 1400,
    height: int = 900,
    session_blob: dict | None = None,
):
    uc = UcChrome()
    await asyncio.to_thread(
        uc.start,
        profile_path=profile_path,
        endpoint=endpoint,
        start_url=start_url,
        width=width,
        height=height,
        session_blob=session_blob,
    )
    pw, browser, page = await attach_playwright(uc)
    return uc, pw, browser, page


async def close_attached(uc: UcChrome | None, pw, browser) -> None:
    if browser is not None:
        try:
            await browser.close()
        except Exception:
            pass
    if pw is not None:
        try:
            await pw.stop()
        except Exception:
            pass
    if uc is not None:
        uc.stop()
