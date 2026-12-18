"""Wire FlipTrack into the flipdesk app. Called once from app/main.py: `install(app)`.

Done here, not in flipdesk files: template search path, Jinja globals, app name,
PWA icons, the /ft-static mount, the eBay-hiding guard and FlipTrack routers.
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from jinja2 import ChoiceLoader, FileSystemLoader
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware

from .. import config, settings, web
from . import orbit

APP_NAME = "FlipTrack"
HERE = Path(__file__).parent
STATIC = HERE / "static"

# Pages and actions that only make sense with an eBay connection. Hidden when
# FLIPTRACK_HIDE_EBAY is on. /ebay/account-deletion and /privacy stay reachable
# (public compliance endpoints, harmless without a connection).
EBAY_PATHS = ("/listings", "/automations", "/settings/ebay", "/ebay/connect", "/ebay/callback",
              "/ebay/manual-code", "/ebay/declined", "/sync/", "/api/search/listings")


def hide_ebay() -> bool:
    return settings.get("FLIPTRACK_HIDE_EBAY") is True


def is_ebay_path(path: str) -> bool:
    return any(path == p or path.startswith(p if p.endswith("/") else p + "/") for p in EBAY_PATHS)


class _Ft:
    """Template global `ft`: live FlipTrack settings (settings.get is cached for 15 s)."""

    @property
    def theme(self) -> str:
        return settings.get("FLIPTRACK_THEME") or "terminal"

    @property
    def orbit(self) -> bool:
        return orbit.ON

    @property
    def stars(self) -> bool:
        return settings.get("FLIPTRACK_STARS") is True

    def rail(self, path: str, admin: bool, auth_mode: str, unread: int = 0) -> dict:
        """Desktop rail (orbit UI): sections, badges and the current section's tabs."""
        m = orbit.menu(path, admin=admin, ebay=not hide_ebay(), account=auth_mode != "none")
        counts = orbit.badges(unread)
        for s in m["sections"]:
            s["badge"] = counts.get(s["key"], 0)
        return m

    @property
    def hide_ebay(self) -> bool:
        return hide_ebay()

    @property
    def simple_nav(self) -> bool:
        return settings.get("FLIPTRACK_SIMPLE_NAV") is True

    def categories(self) -> list[str]:
        from .local import categories
        return categories()

    def sale_presets(self) -> list[dict]:
        from .local import sale_presets, sync_marketplaces
        sync_marketplaces()
        return sale_presets()

    def serial(self, item_id: int | None) -> str:
        from ..db import SessionLocal
        from .local import get_serial
        with SessionLocal() as db:
            return get_serial(db, item_id)

    def test_badge(self, item_id: int | None) -> dict | None:
        """Testing stage of an item for its page subtitle: {stage, label, summary}, or None."""
        if not item_id:
            return None
        from ..db import SessionLocal
        from . import testing
        from ..models import Item
        with SessionLocal() as db:
            stage = testing.stage_of(db, item_id)
            runs = testing.runs_for(db, item_id)
            if not stage and not runs:
                it = db.get(Item, item_id)
                if it is None or testing.kind_for(it.category) is None or it.status not in ("unlisted", "listed"):
                    return None
                return {"stage": "untested", "label": "Not tested · Test", "summary": "Open its test checklist"}
            return {"stage": stage or "testing", "label": "Tested ✓" if stage == "ready" else testing.STAGES.get(stage or "testing"),
                    "summary": testing.summary(runs[0] if runs else None)}

    def menu(self, path: str, admin: bool, auth_mode: str) -> dict:
        from .nav import menu
        return menu(path, admin=admin, ebay=not hide_ebay(), account=auth_mode != "none")


async def _ebay_guard(request: Request, call_next):
    if hide_ebay() and is_ebay_path(request.url.path):
        if request.url.path.startswith("/api/"):
            from fastapi.responses import JSONResponse
            return JSONResponse({"error": "eBay features are hidden"}, status_code=404)
        return web.render(request, "error.html", {
            "code": 404, "detail": "eBay features are hidden. An admin can turn them back on under Settings → FlipTrack."},
            status_code=404)
    return await call_next(request)


def _brand() -> None:
    config.APP_NAME = APP_NAME
    web.templates.env.globals["APP_NAME"] = APP_NAME
    default, *rest = settings.REGISTRY["MFA_ISSUER_NAME"]
    settings.REGISTRY["MFA_ISSUER_NAME"] = (APP_NAME, *rest)
    from ..routers import pwa
    for icon in pwa.ICONS:  # same list object the manifest serves
        src = icon["src"]
        if src.endswith(".svg"):
            icon["src"] = "/ft-static/logo.svg"
        else:
            kind, size = src.rsplit("/", 1)[1].removesuffix(".png").split("-")
            icon["src"] = f"/ft-static/icons/{'maskable' if kind == 'maskable' else 'icon'}-{size}.png"


def install(app: FastAPI) -> None:
    loaders = [web.templates.env.loader, FileSystemLoader(str(HERE / "templates"))]
    if orbit.ON:  # desktop UI: its templates (base.html included) win
        loaders.insert(0, FileSystemLoader(str(HERE / "templates_orbit")))
        web.templates.env.filters.update(whole=orbit.whole, under_title=orbit.under_title)
        web.templates.env.globals["ot_item"] = orbit.item_view
    web.templates.env.loader = ChoiceLoader(loaders)
    web.templates.env.globals["ft"] = _Ft()
    _brand()
    app.mount("/ft-static", StaticFiles(directory=str(STATIC)), name="ft-static")
    # Innermost middleware: runs after auth_guard, so signed-out users still get the login page.
    app.user_middleware.append(Middleware(BaseHTTPMiddleware, dispatch=_ebay_guard))
    # /ft-static/: icons and CSS. /fliptest.py: the bench script (no secrets). /api/items/: only the
    # bench results route lives there, and it checks the bench token itself (routers/testing.py).
    # /api/leads: lead intake (n8n); checks the leads token itself (routers/deals.py).
    # /ft-https/: the local CA's public certificate, fetched by a phone before it can sign in (routers/phone.py).
    extra = tuple(p for p in ("/ft-static/", "/fliptest.py", "/api/items/", "/api/leads", "/ft-https/") if p not in web.PUBLIC_PATHS)
    web.PUBLIC_PATHS = web.PUBLIC_PATHS + extra
    from .local import sync_marketplaces
    sync_marketplaces()
    from .routers import branding, dashboard, deals, ft_settings, items, phone, testing
    for r in (branding.router, dashboard.router, testing.router, deals.router, phone.router, ft_settings.router, items.router):
        app.include_router(r)


def manifest_patch(data: dict) -> dict:
    data.update(name=APP_NAME, short_name=APP_NAME, description="Inventory, profit and bookkeeping for resellers",
                background_color="#0a0a0a", theme_color="#0a0a0a")
    return json.loads(json.dumps(data))
