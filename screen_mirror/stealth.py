"""Patchright over stock Playwright — same as Hub stealth_chrome.

A proxy does not make the browser look human. Stock Playwright talks to Chrome
over CDP in a way Cloudflare fingerprints (`Runtime.enable`, automation flags).
Patchright keeps the Playwright API, with those leaks patched.
"""

from __future__ import annotations

from typing import Any

from screen_mirror.launch import CHROME_LAUNCH_ARGS, installed_chrome_channel

try:
    from patchright.async_api import TimeoutError as TimeoutError
    from patchright.async_api import async_playwright as _async_playwright

    ENGINE = "patchright"
except ImportError:  # pragma: no cover
    from playwright.async_api import TimeoutError as TimeoutError
    from playwright.async_api import async_playwright as _async_playwright

    ENGINE = "playwright"


def async_playwright():
    return _async_playwright()


def persistent_launch_kwargs(
    *,
    proxy: dict[str, str] | None = None,
    viewport: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Headed persistent profile. Same kwargs for login and publish."""
    kwargs: dict[str, Any] = {
        "headless": False,
        "args": list(CHROME_LAUNCH_ARGS),
        "ignore_default_args": ["--enable-automation"],
        "locale": "en-US",
    }
    if proxy:
        kwargs["proxy"] = proxy
    if viewport:
        kwargs["viewport"] = viewport
    channel = installed_chrome_channel()
    if channel:
        kwargs["channel"] = channel
    return kwargs
