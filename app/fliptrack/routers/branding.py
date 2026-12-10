"""FlipTrack icons and manifest. Registered before flipdesk's pwa router, so these routes win."""
from __future__ import annotations

import json

from fastapi import APIRouter
from fastapi.responses import JSONResponse, RedirectResponse

from ...routers import pwa
from ..hooks import manifest_patch

router = APIRouter()


@router.get("/manifest.webmanifest")
def manifest():
    data = manifest_patch(json.loads(pwa.manifest().body))
    for s in data.get("shortcuts", []):
        s["icons"] = [{"src": "/ft-static/icons/icon-96.png", "sizes": "96x96", "type": "image/png"}]
    return JSONResponse(data, media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})


@router.get("/favicon.ico")
def favicon():
    return RedirectResponse("/ft-static/icons/icon-32.png", status_code=301)


@router.get("/apple-touch-icon.png")
@router.get("/apple-touch-icon-precomposed.png")
def apple_icon():
    return RedirectResponse("/ft-static/icons/icon-180.png", status_code=301)
