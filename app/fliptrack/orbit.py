"""Desktop UI ("orbit"): on only when the environment has FLIPTRACK_UI=orbit (set by the desktop
service unit and run-trial.sh). Without it nothing here changes a page.

It swaps the frame (templates_orbit/ is searched first), and holds the rail map, the rail badges
and the extra Home data. nav.py (the web version's simple menu) is left alone.
"""
from __future__ import annotations

import os
import re
from datetime import date

from markupsafe import Markup
from sqlalchemy.orm import Session

from .. import settings
from ..db import SessionLocal
from .nav import _matches, _visible

ON = os.environ.get("FLIPTRACK_UI", "").strip().lower() == "orbit"

# Settings that only mean something in one of the two UIs (hidden, and left untouched on save, in the other).
ONLY_ORBIT = ("FLIPTRACK_STARS",)
ONLY_WEB = ("FLIPTRACK_THEME", "FLIPTRACK_SIMPLE_NAV")

# (label, key, place, show section tabs, pages). Pages are (label, path, flags) as in nav.SECTIONS.
# Without tabs the extra pages are reached by buttons on the page, and only light up the rail entry.
RAIL: list[tuple[str, str, str, bool, list[tuple[str, str, tuple[str, ...]]]]] = [
    ("Home", "home", "top", True, [("Overview", "/", ()), ("Full report", "/reports/overview", ())]),
    ("Deals", "deals", "top", False, [
        ("Inbox", "/deals", ()), ("Add lead", "/deals/new", ()), ("Models", "/deals/models", ()),
        ("Intake setup", "/settings/fliptrack/leads", ("admin",))]),
    ("Stock", "stock", "top", True, [
        ("Items", "/inventory", ()), ("Lots", "/bulk-buys", ()), ("Shelves", "/locations", ()),
        ("Shelf count", "/inventory/reconcile", ())]),
    ("Bench", "bench", "top", True, [("Queue", "/testing", ()), ("Setup", "/settings/fliptrack/bench", ("admin",))]),
    ("Sales", "sales", "top", True, [
        ("Sales", "/sales", ()), ("eBay listings", "/listings", ("ebay",)), ("Automations", "/automations", ("ebay",))]),
    ("Books", "books", "top", True, [
        ("Income statement", "/reports/income", ()), ("Tax report", "/reports/tax", ()),
        ("Expenses", "/ledger", ()), ("Mileage", "/mileage", ())]),
    ("Scan", "scan", "bottom", True, [("Shelf scan", "/scan", ()), ("Test scan", "/testing/scan", ())]),
    ("Alerts", "alerts", "bottom", True, [("Alerts", "/notifications", ()), ("Error checks", "/issues", ())]),
    ("Settings", "settings", "bottom", True, [
        ("FlipTrack", "/settings/fliptrack", ("admin",)), ("App settings", "/settings", ("admin",)),
        ("eBay connection", "/settings/ebay", ("admin", "ebay")), ("Data & backup", "/data", ("admin",)),
        ("Job runs", "/jobs", ("admin",)), ("My account", "/account", ("account",))]),
]
ALIASES = {"/l/": "/locations", "/L/": "/locations"}


def menu(path: str, admin: bool, ebay: bool, account: bool) -> dict:
    """Rail entries, with the one the page is in marked and its tabs."""
    for prefix, target in ALIASES.items():
        if path.startswith(prefix):
            path = target
    sections, best = [], (0, None, None)
    for label, key, place, tabbed, pages in RAIL:
        shown = [{"label": t, "href": p, "on": False} for t, p, f in pages if _visible(f, admin, ebay, account)]
        if not shown:
            continue
        sec = {"label": label, "key": key, "place": place, "href": shown[0]["href"], "on": False,
               "tabs": shown if tabbed and len(shown) > 1 else [], "badge": 0}
        sections.append(sec)
        for tab in shown:
            n = _matches(path, tab["href"])
            if n > best[0]:
                best = (n, sec, tab)
    _, cur, tab = best
    if cur:
        cur["on"] = tab["on"] = True
    return {"sections": sections, "current": cur}


def bench_open(db: Session) -> list[dict]:
    """Test-queue rows that still need work (not passed, not set aside for parts)."""
    from . import testing
    return [r for r in testing.queue(db) if r["stage"] not in ("ready", "parts")]


def badges(unread: int) -> dict[str, int]:
    from . import deals
    with SessionLocal() as db:
        return {"deals": deals.counts(db)["inbox"], "bench": len(bench_open(db)), "alerts": unread or 0}


# ---------- page header, section tabs

_DIV = re.compile(r"<div\b|</div\s*>")


def under_title(body: str, tabs: str) -> Markup:
    """Put the section tabs right after the page's title bar (the first .topbar), in the DOM too.
    flipdesk's templates own that markup, so it is found here instead of editing each of them."""
    body, tabs = str(body), str(tabs).strip()
    start = body.find('<div class="topbar')
    if tabs and start >= 0:
        depth = 0
        for m in _DIV.finditer(body, start):
            depth += -1 if m.group().startswith("</") else 1
            if not depth:
                return Markup(body[:m.end()] + "\n" + tabs + body[m.end():])
    return Markup(tabs + body)


# ---------- item page

def item_view(item_id: int) -> dict:
    """What the item page shows about testing, plus the item's age."""
    from ..models import Item
    from . import testing
    with SessionLocal() as db:
        it = db.get(Item, item_id)
        stage = testing.stage_of(db, item_id)
        runs = testing.runs_for(db, item_id)
        from ..services import reports
        return {
            "stage": stage, "stage_label": testing.STAGES.get(stage) if stage else None,
            "kind": testing.kind_for(it.category),
            "age": (date.today() - reports._acquired(it)).days,
            "runs": [{"id": r.id, "passed": r.passed, "summary": testing.summary(r), "log": bool(r.log_path),
                      "source": "bench script" if r.source == "bench" else "checklist"} for r in runs],
            "listing": testing.listing_line(runs[0]) if runs else None,
        }


def whole(v, plus: bool = False) -> str:
    """Money without cents for lists: $96, +$96, −$18."""
    if v is None:
        return "—"
    n = round(v)
    sign = "−" if n < 0 else "+" if plus and n > 0 else ""
    return f"{sign}{settings.get('CURRENCY_SYMBOL') or '$'}{abs(n):,}"


# ---------- Home

RING_COLORS = ("var(--accent)", "var(--age2)", "var(--age3)", "var(--bad)")
RING_R = 92


def ring(aging: list[dict]) -> list[dict]:
    """SVG stroke arcs for the stock-age ring, one per non-empty bucket, sized by item count."""
    circ = 2 * 3.14159265 * RING_R
    total = sum(r["count"] for r in aging)
    arcs, done = [], 0.0
    gap = 3 if sum(1 for r in aging if r["count"]) > 1 else 0
    for r, color in zip(aging, RING_COLORS):
        if r["count"]:
            frac = r["count"] / total
            arcs.append({"color": color, "dash": f"{max(frac * circ - gap, 1):.1f} {circ:.1f}", "offset": f"{-done * circ:.1f}"})
            done += frac
    return arcs


def home_context(db: Session, aging: list[dict], month: dict) -> dict:
    from ..services import reports
    from ..util import utcnow
    from . import deals, testing
    today = date.today()
    cents = f"{abs(month['net']):,.2f}"
    counts = deals.counts(db)
    bench = [{"item": r["item"], "stage": testing.STAGES.get(r["stage"], r["stage"] or "tested").lower(),
              "kind": (r["kind"] or r["item"].category or "").upper()} for r in bench_open(db)[:4]]
    return {
        "today_label": f"{today:%A, %B} {today.day}",
        "profit": {"sign": "−" if month["net"] < 0 else "", "symbol": settings.get("CURRENCY_SYMBOL") or "$",
                   "whole": cents[:-3], "cents": cents[-3:]},
        "arcs": ring(aging), "in_stock": sum(r["count"] for r in aging),
        "age_labels": ("0–30 days", "31–60", "61–90", "90+"),
        "waiting": deals.inbox(db, "inbox")[:4], "review_count": counts["review"], "bench": bench,
        "checks": [c for c in reports.data_checks(db, utcnow().year) if c["count"] and c["severity"] == "high"],
    }
