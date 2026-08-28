"""
display.py — safe, isolated Xvfb display manager for multi-bot servers.

Copied from the Hub bot. On Windows there is no Xvfb; headed Chrome uses
the real desktop and these functions no-op.
"""

from __future__ import annotations

import os
import subprocess
import time
import logging

log = logging.getLogger("screen_mirror.display")

_DISPLAY_SEARCH_RANGE = range(100, 250)
_XVFB_RESOLUTION = "1920x1080x24"
_XVFB_START_TIMEOUT = 20

_xvfb_proc: subprocess.Popen | None = None
_display_num: int | None = None
_owner_file: str | None = None


def display_socket_exists(display: str) -> bool:
    """True when /tmp/.X11-unix/XN exists for DISPLAY=:N (or host:N)."""
    raw = (display or "").strip()
    if not raw:
        return False
    if raw.startswith(":"):
        num = raw[1:].split(".")[0]
    elif ":" in raw:
        num = raw.rsplit(":", 1)[-1].split(".")[0]
    else:
        return False
    return num.isdigit() and os.path.exists(f"/tmp/.X11-unix/X{num}")


def list_live_displays() -> list[str]:
    """DISPLAY strings for unix sockets that already exist (WSLg :0, etc.)."""
    root = "/tmp/.X11-unix"
    if not os.path.isdir(root):
        return []
    found: list[str] = []
    try:
        names = os.listdir(root)
    except OSError:
        return []
    for name in names:
        if name.startswith("X") and name[1:].isdigit():
            found.append(":" + name[1:])
    found.sort(key=lambda d: (d != ":0", int(d[1:])))
    return found


def _x11_unix_is_readonly() -> bool:
    """WSLg mounts /tmp/.X11-unix as a read-only tmpfs. Xvfb cannot bind there."""
    try:
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 4 and parts[1] == "/tmp/.X11-unix":
                    return "ro" in parts[3].split(",")
    except OSError:
        return False
    return False


def ensure_display() -> str:
    """Use a live X display, or start Xvfb. A set DISPLAY can still be dead."""
    if os.name == "nt":
        return os.environ.get("DISPLAY") or ""
    os.environ.pop("WAYLAND_DISPLAY", None)
    current = (os.environ.get("DISPLAY") or "").strip()
    if current and display_socket_exists(current):
        os.environ["DISPLAY"] = current
        return current
    live = list_live_displays()
    if live:
        chosen = live[0]
        if current:
            log.warning(
                "[display] DISPLAY=%s is dead — using existing %s", current, chosen,
            )
        else:
            log.info("[display] using existing X display %s", chosen)
        os.environ["DISPLAY"] = chosen
        return chosen
    return ensure_xvfb()


def ensure_xvfb() -> str:
    """
    Start a private Xvfb display and set DISPLAY in the current process.

    Returns the display string (e.g. ":137").
    Raises RuntimeError if no free display is found or Xvfb fails to start.
    Safe to call multiple times — idempotent if already started by *this* process.
    """
    global _xvfb_proc, _display_num, _owner_file

    if os.name == "nt":
        return os.environ.get("DISPLAY") or ""

    if _xvfb_proc is not None and _xvfb_proc.poll() is None:
        display = f":{_display_num}"
        os.environ["DISPLAY"] = display
        return display

    if _x11_unix_is_readonly():
        live = list_live_displays()
        if live:
            chosen = live[0]
            log.warning(
                "[display] Xvfb unavailable (WSLg read-only /tmp/.X11-unix) — using %s",
                chosen,
            )
            os.environ["DISPLAY"] = chosen
            os.environ.pop("WAYLAND_DISPLAY", None)
            return chosen
        raise RuntimeError(
            "/tmp/.X11-unix is read-only (WSLg), so Xvfb cannot start, and no live "
            "X display was found. Open a WSLg session or unset the read-only mount."
        )

    display_num = _find_free_display()
    if display_num is None:
        raise RuntimeError(
            f"No free X display found in range "
            f":{_DISPLAY_SEARCH_RANGE.start}–:{_DISPLAY_SEARCH_RANGE.stop - 1}"
        )

    display = f":{display_num}"
    log.info("[display] Starting Xvfb on %s …", display)

    proc = subprocess.Popen(
        ["Xvfb", display, "-screen", "0", _XVFB_RESOLUTION, "-ac", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    socket_path = f"/tmp/.X11-unix/X{display_num}"
    deadline = time.monotonic() + _XVFB_START_TIMEOUT
    while time.monotonic() < deadline:
        if os.path.exists(socket_path):
            break
        if proc.poll() is not None:
            raise RuntimeError(f"Xvfb exited immediately on {display} (rc={proc.returncode})")
        time.sleep(0.25)
    else:
        proc.kill()
        raise RuntimeError(f"Xvfb failed to create socket {socket_path} within {_XVFB_START_TIMEOUT}s")

    owner_path = f"/tmp/.X{display_num}-owner-{os.getpid()}"
    try:
        with open(owner_path, "w") as fh:
            fh.write(f"pid={os.getpid()}\ndisplay={display}\n")
        _owner_file = owner_path
    except OSError as exc:
        log.warning("[display] Could not write owner file: %s", exc)

    _xvfb_proc = proc
    _display_num = display_num

    os.environ["DISPLAY"] = display
    os.environ.pop("WAYLAND_DISPLAY", None)

    log.info("[display] Xvfb ready on %s (pid=%d)", display, proc.pid)
    return display


def shutdown_xvfb() -> None:
    """Terminate only the Xvfb that *this* process started."""
    global _xvfb_proc, _display_num, _owner_file

    if _xvfb_proc is None:
        return

    pid = _xvfb_proc.pid
    log.info("[display] Shutting down Xvfb pid=%d display=:%s …", pid, _display_num)

    try:
        _xvfb_proc.terminate()
        _xvfb_proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        log.warning("[display] Xvfb did not exit cleanly — killing …")
        _xvfb_proc.kill()
        _xvfb_proc.wait()
    except Exception as exc:
        log.warning("[display] Error stopping Xvfb: %s", exc)

    if _owner_file:
        try:
            os.remove(_owner_file)
        except FileNotFoundError:
            pass

    _xvfb_proc = None
    _display_num = None
    _owner_file = None
    log.info("[display] Xvfb stopped.")


def _find_free_display() -> int | None:
    for n in _DISPLAY_SEARCH_RANGE:
        lock_file = f"/tmp/.X{n}-lock"
        socket_file = f"/tmp/.X11-unix/X{n}"

        if os.path.exists(lock_file) or os.path.exists(socket_file):
            if _lock_is_live(lock_file):
                log.debug("[display] :%d in use (live lock), skipping.", n)
                continue
            log.debug("[display] :%d has stale lock, skipping to stay safe.", n)
            continue

        return n
    return None


def _lock_is_live(lock_file: str) -> bool:
    try:
        with open(lock_file) as fh:
            pid = int(fh.read().strip())
        os.kill(pid, 0)
        return True
    except (FileNotFoundError, ValueError):
        return False
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def is_xvfb_active() -> bool:
    return _xvfb_proc is not None and _xvfb_proc.poll() is None
