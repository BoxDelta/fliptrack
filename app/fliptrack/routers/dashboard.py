"""FlipTrack dashboard (design doc): KPI tiles, stock aging, recent sales.

Shown at / when the simple menu is on. flipdesk's full dashboard stays at /reports/overview
(and at / when the simple menu is off, or when its period picker submits to /?period=...).
"""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ... import settings
from ...db import get_db
from ...models import Item, Sale
from ...routers import reports as flipdesk_reports
from ...services import reports
from ...util import utcnow
from ...web import render
from .. import orbit

router = APIRouter()

AGING = [("0–30 days", 0, 30), ("31–60 days", 31, 60), ("61–90 days", 61, 90), ("90+ days", 91, None)]


def stock_aging(db: Session, today: date) -> list[dict]:
    """Unsold stock by days since it was acquired: count and remaining cost per bucket."""
    rows = [{"label": lbl, "lo": lo, "hi": hi, "count": 0, "cost": 0.0} for lbl, lo, hi in AGING]
    for it in db.query(Item).filter(Item.status.in_(("unlisted", "listed"))).all():
        left = max((it.quantity or 1) - (it.quantity_sold or 0), 0)
        if not left:
            continue
        age = (today - reports._acquired(it)).days
        row = next(r for r in rows if age >= r["lo"] and (r["hi"] is None or age <= r["hi"]))
        row["count"] += left
        row["cost"] += (it.unit_cost or 0) * left
    top = max((r["cost"] for r in rows), default=0) or 1
    for r in rows:
        r["cost"] = round(r["cost"], 2)
        r["pct"] = round(r["cost"] / top * 100)
    return rows


@router.get("/")
def home(request: Request, db: Session = Depends(get_db)):
    # The desktop UI always has its own Home; the simple-menu setting belongs to the web UI.
    if "period" in request.query_params or not (orbit.ON or settings.get("FLIPTRACK_SIMPLE_NAV")):
        return flipdesk_reports.dashboard(request, db)
    today = utcnow().date()
    month = reports.summarize(reports.sales_in(db, today.replace(day=1), today))
    stock = reports.inventory_snapshot(db)
    days_to_sell = reports.insights(db, today - timedelta(days=89), today)["avg_days_to_sell"]
    recent = db.query(Sale).filter(Sale.status != "cancelled").order_by(Sale.sale_date.desc()).limit(8).all()
    aging = stock_aging(db, today)
    extra = orbit.home_context(db, aging, month) if orbit.ON else {}
    return render(request, "ft_dashboard.html", {**extra,
        "month": month, "month_label": today.strftime("%B"),
        "stock_value": round(stock["listed_cost"] + stock["unlisted_cost"], 2),
        "stock_count": stock["listed"] + stock["unlisted"], "missing_cost": stock["missing_cost"],
        "days_to_sell": days_to_sell, "aging": aging, "recent": recent,
    })


@router.get("/reports/overview")
def overview(request: Request, db: Session = Depends(get_db)):
    return flipdesk_reports.dashboard(request, db)
