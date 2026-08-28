# Screen Mirror

Standalone copy of the **Medium / LinkedIn live login screen mirroring** used in Account Hub. Chrome runs on the server; the operator sees a live JPEG stream in the browser and clicks/types into it.

This folder is **outside** `scrapper_listing`. Nothing in the original bot/dashboard was changed.

## What this is

Same pipeline as Hub Relogin:

1. **SeleniumBase UC Chrome** opens first (Cloudflare / Turnstile).
2. **Patchright** attaches over CDP (`connect_over_cdp`).
3. **`Page.startScreencast`** pushes JPEG frames over a WebSocket.
4. Browser events (`down` / `up` / `move` / `wheel` / `key`) are mapped onto the real Chrome mouse/keyboard.
5. If CDP attach fails, frames fall back to screenshots (~12 fps).

Hub-only pieces (Postgres, HubDB, Discord, account rows) are **not** included. You pass a profile path, start URL, and optional proxy.

## Layout

```
screen_mirror/
  session.py        # MirrorSession, screencast, click/type  (was live_login.py)
  uc_chrome.py      # UC thread + Playwright attach
  server.py         # FastAPI popup + WebSocket
  stealth.py        # patchright / playwright
  proxy_tunnel.py   # local auth proxy (Chrome cannot prompt for user:pass)
  proxy.py          # parse proxy URL + timezone hint
  display.py        # Xvfb on Linux; no-op on Windows
  launch.py         # Chrome args + profile lock cleanup
  medium.py         # real uid vs anonymous lo_…
  cookies.py        # snapshot / restore cookie jar
  static/           # Chrome-like popup HTML + JS
examples/run.py     # tiny demo app
```

Original files this was taken from:

| Original | Here |
|---|---|
| `services/account_hub/live_login.py` | `session.py` |
| `services/account_hub/uc_chrome.py` | `uc_chrome.py` |
| `dashboard/account_hub/routes.py` (`ws_live_login`) | `server.py` |
| `dashboard/static/account-hub-login-popup.js` | `static/popup.js` |
| `dashboard/templates/account_hub_login_popup.html` | `static/popup.html` |
| `services/account_hub/proxy_tunnel.py` | `proxy_tunnel.py` |
| `services/account_hub/medium_session.py` | `medium.py` |
| `services/account_hub/browser_session.py` | `cookies.py` |
| `utils/display.py` | `display.py` |

## Install

```bash
cd screen_mirroring
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux:   source .venv/bin/activate
pip install -r requirements.txt
python -m patchright install chromium
```

Linux servers still need a real Chrome + Xvfb (same as Hub). Windows uses the desktop display.

## Run the demo

```bash
python examples/run.py
```

Open:

- http://127.0.0.1:8765/screen-mirror/medium?platform=medium
- http://127.0.0.1:8765/screen-mirror/linkedin?platform=linkedin

Optional residential proxy:

```bash
set SCREEN_MIRROR_PROXY=http://user:pass@host:port
```

Click and type in the popup. **Relogin done** snapshots cookies (JSON blob in the POST response).

## Use in another FastAPI project

Copy the `screen_mirror` package (or `pip install -e .` from this folder).

```python
from fastapi import FastAPI
from screen_mirror import MirrorConfig, build_router, register_config

register_config(MirrorConfig(
    session_id="acct-1",
    start_url="https://medium.com/m/signin",
    profile_path="/var/chrome/acct-1",
    proxy="http://user:pass@host:port",  # or None
    platform="medium",                   # "medium" | "linkedin" | ""
))

app = FastAPI()
app.include_router(build_router())  # popup at /screen-mirror/acct-1
```

Or supply configs lazily:

```python
def resolve(session_id: str) -> MirrorConfig:
    return MirrorConfig(
        session_id=session_id,
        start_url="https://www.linkedin.com/login",
        profile_path=f"./profiles/{session_id}",
        platform="linkedin",
    )

app.include_router(build_router(resolve_config=resolve))
```

## WebSocket protocol (exact Hub messages)

**Server → browser**

```json
{"t": "status", "message": "Starting Chrome on the server…"}
{"t": "frame", "b64": "<jpeg>", "w": 1280, "h": 800, "url": "https://…", "logged_in": false, "hint": "…"}
{"t": "error", "message": "…"}
```

**Browser → server**

```json
{"t": "down", "x": 0.42, "y": 0.31, "button": "left"}
{"t": "up", "x": 0.42, "y": 0.31, "button": "left", "dbl": false}
{"t": "move", "x": 0.42, "y": 0.31}
{"t": "wheel", "dx": 0, "dy": 120}
{"t": "key", "key": "a", "ctrl": false, "alt": false, "meta": false, "shift": false}
{"t": "close"}
```

Coordinates are **normalized 0–1** against the 1280×800 viewport, then mapped with `map_click`.

## Programmatic API (no FastAPI)

```python
from screen_mirror import MirrorConfig, start_session, stop_session

session = await start_session(MirrorConfig(
    session_id="demo",
    start_url="https://medium.com/m/signin",
    profile_path="./chrome-profiles/demo",
    platform="medium",
))
b64, url = await session.pull_frame_b64()
await session.handle({"t": "click", "x": 0.5, "y": 0.5})
await stop_session("demo")
```



## Medium notes (same as Hub)

- Homepage is public while logged out. Ready requires a real `uid` cookie, not anonymous `lo_…`.
- Prefer **Sign in with Google** in the mirrored window. Email magic links often stick on `/m/callback`.
- Relogin done is refused until `prove_medium_authenticated()` is true.
