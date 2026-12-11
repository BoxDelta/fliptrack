"""FlipTrack phase 1: branding, Terminal theme, hiding eBay features.

Run:  python tests/test_fliptrack.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile

if "DATA_DIR" not in os.environ:
    _t = tempfile.mkdtemp()
    os.environ["DATA_DIR"] = _t + "/data"
    os.environ["CONFIG_DIR"] = _t + "/config"
os.environ["AUTH_MODE"] = "none"
os.environ.pop("FLIPTRACK_HIDE_EBAY", None)  # this test toggles it through the UI
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient  # noqa: E402

from app import settings  # noqa: E402
from app.main import app  # noqa: E402


def csrf(html: str) -> str:
    return html.split('name="csrf-token" content="', 1)[1].split('"', 1)[0]


def set_ft(c, html, theme, hide, simple=True):
    data = {"_csrf": csrf(html), "FLIPTRACK_THEME": theme}
    if hide:
        data["FLIPTRACK_HIDE_EBAY"] = "on"
    if simple:
        data["FLIPTRACK_SIMPLE_NAV"] = "on"
    r = c.post("/settings/fliptrack/save", data=data, follow_redirects=False)
    assert r.status_code == 303, r.status_code
    settings.invalidate()


def sidebar(html):
    return html.split('<aside class="side">', 1)[1].split("</aside>", 1)[0]


def tabs(html):
    return html.split('<nav class="ft-tabs"', 1)[1].split("</nav>", 1)[0] if 'class="ft-tabs"' in html else ""


def main():
    from app.fliptrack.hooks import is_ebay_path
    from app.fliptrack.nav import menu

    # menu map: every page lands in one section; eBay/admin/account tabs follow their flags
    m = menu("/inventory/42/edit", admin=True, ebay=False, account=True)
    assert [s["label"] for s in m["sections"]] == ["Dashboard", "Deal inbox", "Inventory", "Testing", "Sales", "Settings"], m["sections"]
    assert m["current"]["label"] == "Inventory" and [t["label"] for t in m["current"]["tabs"] if t["on"]] == ["Items"]
    assert [t["label"] for t in menu("/inventory/reconcile", True, False, True)["current"]["tabs"] if t["on"]] == ["Shelf count"]
    assert menu("/L/A1", True, False, True)["current"]["label"] == "Inventory"
    assert menu("/settings/fliptrack", True, False, True)["current"]["tabs"][0]["on"]
    assert "Listings" in [s["label"] for s in menu("/", True, True, True)["sections"]]
    non_admin = menu("/account", False, False, True)
    assert [t["label"] for t in non_admin["sections"][-1]["tabs"]] == ["Alerts", "Error checks", "My account"]
    assert non_admin["sections"][-1]["href"] == "/notifications"
    assert "My account" not in [t["label"] for t in menu("/", True, False, False)["sections"][-1]["tabs"]]
    from app.services import scheduler

    assert is_ebay_path("/listings") and is_ebay_path("/sync/full_sync") and is_ebay_path("/settings/ebay")
    assert not is_ebay_path("/listings-x") and not is_ebay_path("/settings") and not is_ebay_path("/ebay/account-deletion")

    with TestClient(app) as c:
        # defaults: FlipTrack name, Terminal theme, eBay hidden
        html = c.get("/").text
        assert "FlipTrack" in html and "FlipDesk" not in html
        assert "/ft-static/terminal.css" in html and "/ft-static/logo.svg" in html
        assert "eBay listings" not in html and "Relist · reprice · promote" not in html
        assert "eBay isn't connected" not in html and "uses the eBay API" not in html
        assert c.get("/ft-static/terminal.css").status_code == 200
        assert "/ft-static/terminal.js" in html and c.get("/ft-static/terminal.js").status_code == 200
        for p in ("/inventory", "/inventory/new", "/sales", "/sales/new", "/ledger", "/inventory/quick-edit"):
            assert "eBay" not in re.sub(r"<option[^>]*>[^<]*</option>", "", c.get(p).text.split("<main", 1)[1]), p
        assert c.get("/ft-static/fonts/JetBrainsMono-Regular.woff2").status_code == 200
        for p in ("/listings", "/automations", "/settings/ebay"):
            assert c.get(p).status_code == 404, p
        assert c.post("/sync/full_sync", data={"_csrf": csrf(html)}).status_code == 404
        ids = set(scheduler.next_runs())
        assert not ids & {"sync_orders", "sync_listings", "sync_finances", "relist", "promote"}, ids
        assert "backup" in ids

        m = c.get("/manifest.webmanifest").json()
        assert m["name"] == "FlipTrack" and all(i["src"].startswith("/ft-static/") for i in m["icons"])
        assert c.get("/favicon.ico", follow_redirects=False).headers["location"].startswith("/ft-static/")

        # simple menu (default on): design-doc sections, other pages as tabs, phone bottom bar
        side = sidebar(html)
        for label in ("Dashboard", "Inventory", "Sales", "Settings"):
            assert f"<span>{label}</span>" in side, label
        for old in ("Expense ledger", "Mileage", "Reconciliation sheet", "Bulk buys", "Error detection", "Income statement"):
            assert old not in side, old
        assert 'class="ft-bottom"' in html and ">Stock<" in html and ">Deals<" in html
        assert "Profit this month" in html and "Stock aging" in html and "Recent sales" in html
        assert ">Full report<" in tabs(html)
        led = c.get("/ledger").text
        assert [x in tabs(led) for x in ("Expenses", "Mileage", "Sales")] == [True, True, True]
        assert 'href="/ledger" class="on"' in tabs(led)
        assert "Lots" in tabs(c.get("/bulk-buys").text)
        full = c.get("/reports/overview").text
        assert "Profit this month" not in full and "<h1>Dashboard</h1>" in full
        assert "Profit this month" not in c.get("/?period=30d").text  # flipdesk's period picker posts to /

        page = c.get("/settings/fliptrack")
        assert "FLIPTRACK_SIMPLE_NAV" in page.text and 'href="/settings/fliptrack" class="on"' in tabs(page.text)

        # simple menu off -> flipdesk's sidebar and dashboard come back
        set_ft(c, page.text, "terminal", hide=True, simple=False)
        html = c.get("/").text
        assert "Expense ledger" in sidebar(html) and 'class="ft-bottom"' not in html and "Profit this month" not in html
        set_ft(c, html, "terminal", hide=True)
        page = c.get("/settings/fliptrack")
        assert page.status_code == 200 and "FLIPTRACK_HIDE_EBAY" in page.text

        # turn eBay back on + classic theme
        set_ft(c, page.text, "classic", hide=False)
        html = c.get("/").text
        assert "/ft-static/terminal.css" not in html and "<span>Listings</span>" in sidebar(html)
        assert "eBay listings" in tabs(c.get("/listings").text)
        assert c.get("/listings").status_code == 200
        assert "sync_orders" in scheduler.next_runs() and "relist" in scheduler.next_runs()

        # and off again
        set_ft(c, html, "terminal", hide=True)
        assert "relist" not in scheduler.next_runs()
        assert c.get("/automations").status_code == 404
    print("ok")


if __name__ == "__main__":
    main()
