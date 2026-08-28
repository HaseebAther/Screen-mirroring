"""Chrome launch args and profile lock cleanup — same as Hub browser_login."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

CHROME_LAUNCH_ARGS = [
    "--no-sandbox",
    "--disable-blink-features=AutomationControlled",
]
if os.name != "nt":
    CHROME_LAUNCH_ARGS.append("--ozone-platform=x11")

LOGIN_URLS: dict[str, str] = {
    "medium": "https://medium.com/m/signin",
    "linkedin": "https://www.linkedin.com/login",
    "github": "https://github.com/login",
}


def installed_chrome_channel() -> str | None:
    """Prefer real Chrome so Cloudflare is less likely to stick on Medium."""
    for path in (
        "/usr/bin/google-chrome-stable",
        "/usr/bin/google-chrome",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ):
        if Path(path).exists():
            return "chrome"
    return None


def _kill_chrome_for_profile(profile_path: str) -> None:
    """Stop leftover Chrome still holding this user-data-dir (blocks port 9222)."""
    path = str(Path(profile_path).resolve())
    if not path or path in ("/", "\\"):
        return
    needle = f"user-data-dir={path}"
    try:
        out = subprocess.check_output(["pgrep", "-f", needle], text=True)
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return
    pids = []
    for raw in out.split():
        try:
            pid = int(raw)
        except ValueError:
            continue
        if pid > 1:
            pids.append(pid)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        alive = []
        for pid in pids:
            try:
                os.kill(pid, sig)
                alive.append(pid)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        pids = alive
        if not pids:
            return
        time.sleep(0.4)


def clear_stale_profile_locks(profile_path: str) -> None:
    _kill_chrome_for_profile(profile_path)
    root = Path(profile_path)
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie", "DevToolsActivePort"):
        target = root / name
        try:
            if target.exists() or target.is_symlink():
                target.unlink()
        except OSError:
            pass


def prepare_display() -> str:
    from screen_mirror.display import ensure_display
    return ensure_display()
