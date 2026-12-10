"""Settings → FlipTrack: theme and eBay visibility. Admin-only (under /settings)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ... import settings
from ...db import get_db
from ...routers.system import _save_group
from ...services import scheduler
from ...web import form, redirect, render

router = APIRouter()
GROUP = "fliptrack"


@router.get("/settings/fliptrack")
def page(request: Request):
    return render(request, "ft_settings.html", {"fields": settings.group(GROUP)})


@router.post("/settings/fliptrack/save")
async def save(request: Request, db: Session = Depends(get_db)):
    f = await form(request)
    settings.set_many(db, _save_group(f, GROUP))
    scheduler.reschedule()  # eBay jobs start/stop with FLIPTRACK_HIDE_EBAY
    from ..local import sync_marketplaces
    settings.invalidate()
    sync_marketplaces()
    return redirect("/settings/fliptrack", request, "FlipTrack settings saved.")
