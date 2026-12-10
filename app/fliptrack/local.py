"""Local selling: PC part categories, sale presets and item serial numbers (fork plan phase 2)."""
from __future__ import annotations

from sqlalchemy.orm import Session

from .. import settings
from .models import ItemDetail

# Marketplaces for selling locally; put first in flipdesk's marketplace list (see hooks.install).
LOCAL_MARKETPLACES = ["Facebook Marketplace", "Kijiji", "Craigslist", "Cash"]


def _split(raw: str | None) -> list[str]:
    return [p.strip() for p in (raw or "").replace("\n", ",").split(",") if p.strip()]


def categories() -> list[str]:
    return _split(settings.get("FLIPTRACK_CATEGORIES"))


def sale_presets() -> list[dict]:
    """FLIPTRACK_SALE_PRESETS, e.g. "Kijiji=0, Cash=0": marketplace name and fee as a % of the sale."""
    out = []
    for part in _split(settings.get("FLIPTRACK_SALE_PRESETS")):
        name, _, pct = part.partition("=")
        try:
            fee = float(pct.strip().rstrip("%")) if pct.strip() else 0.0
        except ValueError:
            fee = 0.0
        if name.strip():
            out.append({"name": name.strip(), "fee_pct": max(fee, 0.0)})
    return out


def marketplaces(base: list[str]) -> list[str]:
    """Local marketplaces and preset names first, then flipdesk's list, without duplicates."""
    seen, out = set(), []
    for m in LOCAL_MARKETPLACES + [p["name"] for p in sale_presets()] + list(base):
        if m.lower() not in seen:
            seen.add(m.lower())
            out.append(m)
    if "Other" in out:  # keep the catch-all last
        out.remove("Other")
        out.append("Other")
    return out


def get_serial(db: Session, item_id: int | None) -> str:
    if not item_id:
        return ""
    row = db.get(ItemDetail, item_id)
    return (row.serial or "") if row else ""


def set_serial(db: Session, item_id: int, serial: str | None) -> None:
    serial = (serial or "").strip()[:120] or None
    row = db.get(ItemDetail, item_id)
    if row is None:
        if serial is None:
            return
        row = ItemDetail(item_id=item_id)
        db.add(row)
    row.serial = serial
    db.commit()


def find_by_serial(db: Session, q: str) -> list[int]:
    q = (q or "").strip()
    if len(q) < 3:
        return []
    return [r.item_id for r in db.query(ItemDetail).filter(ItemDetail.serial.ilike(f"%{q}%")).limit(50)]


_FLIPDESK_MARKETPLACES: list[str] | None = None


def sync_marketplaces() -> None:
    """Rewrite flipdesk's MARKETPLACES list in place (the sale form's dropdown reads it)."""
    global _FLIPDESK_MARKETPLACES
    from ..services import reports
    if _FLIPDESK_MARKETPLACES is None:
        _FLIPDESK_MARKETPLACES = list(reports.MARKETPLACES)
    try:
        new = marketplaces(_FLIPDESK_MARKETPLACES)
    except Exception:  # settings not readable yet (before init_db): static local list only
        new = LOCAL_MARKETPLACES + [m for m in _FLIPDESK_MARKETPLACES if m not in LOCAL_MARKETPLACES]
    reports.MARKETPLACES[:] = new
