"""Saves the item serial number around flipdesk's item create/edit handlers.

These routes are registered before flipdesk's (hooks.install), so they win; each one calls the
flipdesk handler with the same request (the parsed form is cached on it) and then stores the
`ft_serial` field in FlipTrack's own table.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...db import get_db
from ...models import Item
from ...routers import inventory
from ..local import set_serial

router = APIRouter()


@router.post("/inventory/new")
async def item_create(request: Request, db: Session = Depends(get_db)):
    before = db.query(func.max(Item.id)).scalar() or 0
    resp = await inventory.item_create(request, db)
    f = await request.form()
    new = db.query(Item.id).filter(Item.id > before).order_by(Item.id.desc()).first()
    if new and "ft_serial" in f:
        set_serial(db, new[0], f.get("ft_serial"))
    return resp


@router.post("/inventory/{iid}/edit")
async def item_update(iid: int, request: Request, db: Session = Depends(get_db)):
    resp = await inventory.item_update(iid, request, db)
    f = await request.form()
    if "ft_serial" in f:
        set_serial(db, iid, f.get("ft_serial"))
    return resp
