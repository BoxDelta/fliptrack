"""Settings → FlipTrack: theme and eBay visibility. Admin-only (under /settings)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ... import settings
from ...db import get_db
from ...routers.system import _save_group
from ...services import scheduler
from ...web import form, redirect, render
from .. import orbit

router = APIRouter()
GROUP = "fliptrack"


def _other_ui() -> tuple[str, ...]:
    """Settings of the UI that isn't running: not shown, and not reset by saving this page."""
    return orbit.ONLY_WEB if orbit.ON else orbit.ONLY_ORBIT


@router.get("/settings/fliptrack")
def page(request: Request):
    return render(request, "ft_settings.html", {"fields": [x for x in settings.group(GROUP) if x["key"] not in _other_ui()]})


@router.post("/settings/fliptrack/save")
async def save(request: Request, db: Session = Depends(get_db)):
    f = await form(request)
    settings.set_many(db, {k: v for k, v in _save_group(f, GROUP).items() if k not in _other_ui()})
    scheduler.reschedule()  # eBay jobs start/stop with FLIPTRACK_HIDE_EBAY
    from ..local import sync_marketplaces
    settings.invalidate()
    sync_marketplaces()
    return redirect("/settings/fliptrack", request, "FlipTrack settings saved.")
