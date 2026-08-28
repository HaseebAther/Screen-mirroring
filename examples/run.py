"""Standalone demo — no Account Hub, no scraper bot.

    pip install -r requirements.txt
    python examples/run.py

Then open:

    http://127.0.0.1:8765/screen-mirror/medium?platform=medium
    http://127.0.0.1:8765/screen-mirror/linkedin?platform=linkedin

Optional proxy:

    set SCREEN_MIRROR_PROXY=http://user:pass@host:port
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI
from screen_mirror import MirrorConfig, build_router, register_config
from screen_mirror.launch import LOGIN_URLS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

PROFILES = ROOT / "chrome-profiles"
PROXY = os.environ.get("SCREEN_MIRROR_PROXY") or None


def resolve(session_id: str) -> MirrorConfig | None:
    platform = session_id.strip().lower()
    if platform not in LOGIN_URLS:
        return None
    return MirrorConfig(
        session_id=session_id,
        start_url=LOGIN_URLS[platform],
        profile_path=str(PROFILES / platform),
        proxy=PROXY,
        platform=platform,
    )


app = FastAPI(title="Screen Mirror")
app.include_router(build_router(resolve_config=resolve))


@app.get("/")
def index() -> dict:
    return {
        "medium": "/screen-mirror/medium?platform=medium",
        "linkedin": "/screen-mirror/linkedin?platform=linkedin",
    }


if __name__ == "__main__":
    import uvicorn

    for platform, url in LOGIN_URLS.items():
        if platform == "github":
            continue
        register_config(resolve(platform))
    uvicorn.run(app, host="127.0.0.1", port=8765, reload=False)
