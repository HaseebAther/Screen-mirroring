"""FastAPI popup + WebSocket — drop this router into any app."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from screen_mirror.session import (
    FRAME_INTERVAL_S,
    PLATFORM_MEDIUM,
    MirrorConfig,
    freeze_session,
    frame_payload,
    get_session,
    persist_live_session,
    register_config,
    start_session,
    stop_session,
)

log = logging.getLogger("screen_mirror.server")

_STATIC = Path(__file__).resolve().parent / "static"
_POPUP_HTML = (_STATIC / "popup.html").read_text(encoding="utf-8")
_POPUP_JS = (_STATIC / "popup.js").read_text(encoding="utf-8")


def build_router(
    *,
    prefix: str = "/screen-mirror",
    resolve_config=None,
) -> APIRouter:
    """Mount this on any FastAPI app.

    ``resolve_config(session_id) -> MirrorConfig`` is optional. If omitted,
    call ``register_config(MirrorConfig(...))`` before the operator opens the
    popup, or pass query params on the popup URL.
    """
    router = APIRouter(prefix=prefix, tags=["screen-mirror"])

    def _cfg(session_id: str, start_url: str = "", platform: str = "", profile: str = "", proxy: str = "") -> MirrorConfig:
        if resolve_config is not None:
            cfg = resolve_config(session_id)
            if cfg is not None:
                return cfg
        from screen_mirror.session import _pending
        existing = _pending.get(session_id)
        if existing:
            return existing
        if not start_url and not platform:
            raise HTTPException(
                400,
                "Unknown session. Call register_config() first, or pass "
                "?url=&platform=&profile= on the popup URL.",
            )
        from screen_mirror.launch import LOGIN_URLS
        cfg = MirrorConfig(
            session_id=session_id,
            start_url=start_url or LOGIN_URLS.get(platform, ""),
            profile_path=profile or str(Path.cwd() / "chrome-profiles" / session_id),
            proxy=proxy or None,
            platform=platform,
        )
        register_config(cfg)
        return cfg

    @router.get("/{session_id}", response_class=HTMLResponse)
    async def popup(
        session_id: str,
        url: str = "",
        platform: str = "",
        profile: str = "",
        proxy: str = "",
    ) -> HTMLResponse:
        cfg = _cfg(session_id, url, platform, profile, proxy)
        html = (
            _POPUP_HTML
            .replace("{{SESSION_ID}}", json.dumps(session_id))
            .replace("{{PLATFORM}}", json.dumps(cfg.platform or platform or "site"))
            .replace("{{PREFIX}}", json.dumps(prefix.rstrip("/")))
            .replace("{{POPUP_JS}}", _POPUP_JS)
        )
        return HTMLResponse(html)

    @router.websocket("/{session_id}/ws")
    async def ws_live(ws: WebSocket, session_id: str) -> None:
        await ws.accept()
        try:
            await ws.send_json({"t": "status", "message": "Starting Chrome on the server…"})
        except Exception:
            pass
        from screen_mirror.session import _pending
        cfg = _pending.get(session_id)
        if cfg is None and resolve_config is not None:
            cfg = resolve_config(session_id)
        if cfg is None:
            await ws.send_json({
                "t": "error",
                "message": "Unknown session. Open the popup URL first or call register_config().",
            })
            await ws.close()
            return
        try:
            session = await start_session(cfg)
            try:
                await ws.send_json({"t": "status", "message": "Chrome is open — sending frames…"})
            except Exception:
                pass
        except Exception as exc:
            log.exception("live login start session=%s", session_id)
            await ws.send_json({"t": "error", "message": f"Could not start Chrome: {exc}"})
            await ws.close()
            return

        async def send_frames() -> None:
            last_logged: bool | None = None
            while not session.stop.is_set():
                started = asyncio.get_running_loop().time()
                try:
                    b64, url = await session.pull_frame_b64()
                    if session._operator_done or session.stop.is_set():
                        return
                    hint = None
                    if session.platform == PLATFORM_MEDIUM:
                        try:
                            hint = await session.nudge_stuck_medium_callback(url)
                        except Exception:
                            log.exception("medium callback nudge session=%s", session_id)
                        url = session.url() or url
                    url_ok = session.looks_logged_in(url)
                    if session.platform == PLATFORM_MEDIUM:
                        logged = bool(url_ok and await session.prove_medium_authenticated())
                    else:
                        logged = bool(url_ok)
                    if logged != last_logged and not session._operator_done:
                        last_logged = logged
                        if cfg.on_logged_in is not None:
                            try:
                                result = cfg.on_logged_in(logged)
                                if asyncio.iscoroutine(result):
                                    await result
                            except Exception:
                                log.exception("on_logged_in callback session=%s", session_id)
                    if session._operator_done or session.stop.is_set():
                        return
                    payload = frame_payload(session, url=url, b64=b64, logged_in=logged)
                    if hint and not logged:
                        payload["hint"] = hint
                    await ws.send_json(payload)
                except Exception as exc:
                    try:
                        await ws.send_json({"t": "error", "message": str(exc)})
                    except Exception:
                        return
                    await asyncio.sleep(0.8)
                    continue
                if session._cdp is None:
                    delay = FRAME_INTERVAL_S - (asyncio.get_running_loop().time() - started)
                    if delay > 0:
                        await asyncio.sleep(delay)

        sender = asyncio.create_task(send_frames())
        try:
            while True:
                msg = await ws.receive_json()
                if not isinstance(msg, dict):
                    continue
                if msg.get("t") == "close":
                    break
                if msg.get("t") == "move":
                    asyncio.create_task(session.handle(msg))
                    continue
                await session.handle(msg)
        except WebSocketDisconnect:
            pass
        except Exception:
            log.exception("live login websocket session=%s", session_id)
        finally:
            sender.cancel()
            await stop_session(session_id)

    @router.post("/{session_id}/done")
    async def relogin_done(session_id: str) -> JSONResponse:
        session = await get_session(session_id)
        if session is None:
            raise HTTPException(400, "Open the login window first, then click Relogin done.")
        if session.platform == PLATFORM_MEDIUM:
            if not await session.prove_medium_authenticated():
                raise HTTPException(
                    400,
                    "Medium is still logged out in this window (anonymous session). "
                    "Complete Sign in with Google/email until Write works without a "
                    "Sign in button, then Relogin done.",
                )
        blob = await persist_live_session(session_id)
        await freeze_session(session_id)
        await stop_session(session_id)
        return JSONResponse({
            "ok": True,
            "session_id": session_id,
            "platform": session.platform,
            "cookies": len((blob or {}).get("cookies") or []) if blob else 0,
            "blob": blob,
        })

    return router
