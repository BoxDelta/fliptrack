"""Simple menu (FLIPTRACK_SIMPLE_NAV): the design doc's sidebar sections, with every flipdesk page
reachable as a tab inside one of them. Nothing is removed; turning the setting off restores
flipdesk's original sidebar.

Design-doc sidebar: Dashboard, Deal inbox, Inventory, Testing, Listings, Sales, Settings.
"""
from __future__ import annotations

# Each tab: (label, path, flags). Flags: "admin" (admins only), "ebay" (only when eBay is shown),
# "account" (only when sign-in is on).
SECTIONS: list[tuple[str, str, list[tuple[str, str, tuple[str, ...]]]]] = [
    ("Dashboard", "dash", [
        ("Overview", "/", ()),
        ("Full report", "/reports/overview", ()),
        ("Income statement", "/reports/income", ()),
        ("Tax report", "/reports/tax", ()),
    ]),
    ("Deal inbox", "deal", [
        ("Inbox", "/deals", ()),
        ("Add lead", "/deals/new", ()),
        ("Models", "/deals/models", ()),
        ("Intake setup", "/settings/fliptrack/leads", ("admin",)),
    ]),
    ("Inventory", "stock", [
        ("Items", "/inventory", ()),
        ("Lots", "/bulk-buys", ()),
        ("Locations & labels", "/locations", ()),
        ("Shelf count", "/inventory/reconcile", ()),
        ("Scan", "/scan", ()),
    ]),
    ("Testing", "test", [
        ("Queue", "/testing", ()),
        ("Bench setup", "/settings/fliptrack/bench", ("admin",)),
    ]),
    ("Listings", "list", [
        ("eBay listings", "/listings", ("ebay",)),
        ("Relist · reprice · promote", "/automations", ("ebay",)),
    ]),
    ("Sales", "sales", [
        ("Sales", "/sales", ()),
        ("Expenses", "/ledger", ()),
        ("Mileage", "/mileage", ()),
    ]),
    ("Settings", "settings", [
        ("FlipTrack", "/settings/fliptrack", ("admin",)),
        ("App settings", "/settings", ("admin",)),
        ("eBay connection", "/settings/ebay", ("admin", "ebay")),
        ("Data & backup", "/data", ("admin",)),
        ("Alerts", "/notifications", ()),
        ("Error checks", "/issues", ()),
        ("Job runs", "/jobs", ("admin",)),
        ("My account", "/account", ("account",)),
    ]),
]

# Pages whose URL doesn't start with a tab's path.
ALIASES = {"/l/": "/locations", "/L/": "/locations"}


def _visible(flags: tuple[str, ...], admin: bool, ebay: bool, account: bool) -> bool:
    return not (("admin" in flags and not admin) or ("ebay" in flags and not ebay) or ("account" in flags and not account))


def _matches(path: str, tab: str) -> int:
    """Length of the match (longest wins), 0 if none. "/" only matches itself."""
    if tab == "/":
        return 1 if path == "/" else 0
    return len(tab) if path == tab or path.startswith(tab + "/") else 0


def menu(path: str, admin: bool, ebay: bool, account: bool) -> dict:
    """Sections for the sidebar and the tabs of the section the current page is in."""
    for prefix, target in ALIASES.items():
        if path.startswith(prefix):
            path = target
    sections, best = [], (0, None, None)
    for label, key, tabs in SECTIONS:
        shown = [(t, p) for t, p, f in tabs if _visible(f, admin, ebay, account)]
        if not shown:
            continue
        sec = {"label": label, "key": key, "href": shown[0][1], "tabs": [{"label": t, "href": p} for t, p in shown]}
        sections.append(sec)
        for tab in sec["tabs"]:
            n = _matches(path, tab["href"])
            if n > best[0]:
                best = (n, sec, tab)
    _, cur, cur_tab = best
    for s in sections:
        s["on"] = s is cur
        for t in s["tabs"]:
            t["on"] = t is cur_tab
    return {"sections": sections, "current": cur}
