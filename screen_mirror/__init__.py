"""Drop-in screen mirroring: UC Chrome + CDP screencast + click/type over WebSocket.

Extracted from Account Hub live login (Medium / LinkedIn). This package does
not import Hub DB, Discord, or the scraper bot.
"""

from screen_mirror.session import (
    FRAME_INTERVAL_S,
    JPEG_QUALITY,
    VIEW_H,
    VIEW_W,
    MirrorConfig,
    MirrorSession,
    freeze_session,
    frame_payload,
    get_session,
    map_click,
    persist_live_session,
    register_config,
    start_session,
    stop_session,
)
from screen_mirror.server import build_router

__all__ = [
    "FRAME_INTERVAL_S",
    "JPEG_QUALITY",
    "VIEW_H",
    "VIEW_W",
    "MirrorConfig",
    "MirrorSession",
    "build_router",
    "freeze_session",
    "frame_payload",
    "get_session",
    "map_click",
    "persist_live_session",
    "register_config",
    "start_session",
    "stop_session",
]
