"""FlipTrack desktop UI (FLIPTRACK_UI=orbit): frame, every page, rail links, Home, Deals, starfield switch.
Also that the web UI (no FLIPTRACK_UI) is left alone (run in a second process).

Run: .venv/bin/python tests/test_ft_orbit.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from datetime import date, timedelta

WEB = "--web" in sys.argv
D = tempfile.mkdtemp()
os.environ.update(DATA_DIR=f"{D}/data", CONFIG_DIR=f"{D}/config", AUTH_MODE="none")
os.environ.pop("FLIPTRACK_HIDE_EBAY", None)
os.environ.pop("FLIPTRACK_UI", None)
if not WEB:
    os.environ["FLIPTRACK_UI"] = "orbit"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

ASSETS = ("orbit.css", "sky.js")


def csrf(html: str) -> str:
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


def seed(db) -> dict:
    """A little of everything: lot, shelf, items of different ages, sales, a test stage, leads, an alert."""
    from app.fliptrack import deals as DL
    from app.fliptrack.models import CatalogModel
    from app.models import BulkBuy, Item, Location, Notification, Sale
    from app.util import utcnow

    today, now = date.today(), utcnow()
    DL.ensure_catalog(db)
    for name, value in (("RTX 3060 12GB", 300), ("RTX 3070", 340), ("Ryzen 5 3600", 90)):
        db.query(CatalogModel).filter_by(name=name).one().resale = value
    shelf = Location(code="L0001", name="TOTE-3")
    lot = BulkBuy(name="Kelowna tower", total_cost=210, purchase_date=today - timedelta(days=9))
    db.add_all([shelf, lot])
    db.flush()
    items = [Item(title=t, category=c, cost=cost, status="unlisted", quantity=1, purchase_date=today - timedelta(days=age))
             for t, c, cost, age in (("RTX 3060 12GB, EVGA XC", "GPU", 105, 9), ("Corsair RM750", "PSU", 45, 40),
                                     ("OptiPlex 5060", "Whole PC", 80, 70), ("2x8GB DDR4", "RAM", 25, 120),
                                     ("RX 6600 MSI", "GPU", 110, 3))]
    items[0].location_id, items[0].storage_location, items[0].bulk_buy_id = shelf.id, shelf.name, lot.id
    db.add_all(items)
    db.flush()
    sales = []
    for n, (title, price, cost, ago) in enumerate((("RX 6700 XT", 196, 100, 1), ("16GB DDR4 kit", 47, 25, 3),
                                                   ("Ryzen 5 5600", 111, 70, 5), ("1TB NVMe", 58, 40, 6))):
        sales.append(Sale(marketplace="Kijiji", order_id=f"seed-{n}", title=title, sale_price=price, cogs_override=cost,
                          sale_date=now - timedelta(days=ago), status="completed", source="manual"))
    db.add_all(sales)
    db.add(Notification(title="Sample alert", body="Seeded", kind="info"))
    db.commit()
    leads = {}
    for key, title, price, city, source in (
            ("buy", "EVGA RTX 3060 12GB", 150, "Vernon", "Kijiji"), ("negotiate", "MSI RTX 3070 Ventus", 260, "Kelowna", "Craigslist"),
            ("skip", "Ryzen 5 3600 with cooler", 140, "Lumby", "Kijiji"), ("review", "Gaming PC RTX 3070 Ryzen 5 5600X", 700, "Kelowna", "Kijiji")):
        lead, _ = DL.add_lead(db, {"title": title, "price": price, "city": city, "source": source,
                                   "url": f"https://example.com/ad/{key}"})
        leads[key] = lead.id
    return {"item": items[0].id, "lot": lot.id, "sale": sales[0].id, "shelf": shelf.code, "leads": leads}


def pages(ids: dict) -> list[str]:
    lead, i = ids["leads"]["buy"], ids["item"]
    return [
        "/", "/?period=30d", "/reports/overview", "/reports/income", "/reports/tax",
        "/deals", "/deals?tab=review", "/deals?tab=bought", "/deals?tab=skipped", f"/deals?sel={lead}", "/deals?sel=junk",
        "/deals/new", f"/deals/{lead}", f"/deals/{ids['leads']['review']}", "/deals/models",
        "/inventory", "/inventory/new", "/inventory/quick-edit", f"/inventory/{i}", f"/inventory/{i}/edit",
        "/inventory/reconcile", "/bulk-buys", f"/bulk-buys/{ids['lot']}", "/locations", "/locations/labels",
        f"/locations/{ids['shelf']}", "/scan", "/testing", f"/testing/{i}", "/testing/scan", "/testing/labels",
        "/sales", "/sales/new", f"/sales/{ids['sale']}", "/ledger", "/mileage", "/notifications", "/issues",
        "/settings", "/settings?tab=about", "/settings?tab=users", "/settings/fliptrack", "/settings/fliptrack/phone",
        "/settings/fliptrack/bench", "/settings/fliptrack/leads", "/data", "/jobs", "/privacy", "/setup", "/login",
    ]


EBAY = ["/listings", "/automations", "/settings/ebay"]


def check_web():
    """Without FLIPTRACK_UI: no desktop assets, no desktop setting, the old templates."""
    from app.db import SessionLocal

    with TestClient(app) as c:
        with SessionLocal() as db:
            ids = seed(db)
        for p in pages(ids):
            r = c.get(p)
            assert r.status_code == 200, (p, r.status_code)
            assert not any(a in r.text for a in ASSETS) and 'class="orbit"' not in r.text and "ot-" not in r.text, p
        html = c.get("/settings/fliptrack").text
        assert "FLIPTRACK_STARS" not in html and "FLIPTRACK_THEME" in html and "FLIPTRACK_SIMPLE_NAV" in html
        assert "Theme and which flipdesk features are shown." in html
        # saving the web page leaves the desktop-only setting alone
        from app import settings
        with SessionLocal() as db:
            settings.set_one(db, "FLIPTRACK_STARS", "true")
        c.post("/settings/fliptrack/save", data={"_csrf": csrf(html), "FLIPTRACK_HIDE_EBAY": "on"})
        assert settings.get("FLIPTRACK_STARS") is True
        assert "Deal inbox</h1>" in c.get("/deals").text


def main():
    from app import settings
    from app.db import SessionLocal
    from app.fliptrack.models import Lead
    from app.models import Item

    with TestClient(app) as c:
        # empty database first: the empty states
        home = c.get("/").text
        assert "No sales yet" in home and "No open deals" in home and "Nothing waiting for a test" in home
        assert 'class="ot-ring-n">0<' in home
        assert "No leads here yet" in c.get("/deals").text
        with SessionLocal() as db:
            ids = seed(db)

        # every page renders in the new frame, and every rail / section link resolves
        links = set()
        for p in pages(ids):
            r = c.get(p)
            assert r.status_code == 200, (p, r.status_code)
            assert "/ft-static/orbit.css" in r.text and "terminal.css" not in r.text, p
            if p not in ("/setup", "/login"):
                assert '<aside class="side">' in r.text, p
            for nav in re.findall(r'<(?:nav|aside)\b.*?</(?:nav|aside)>', r.text, re.S):
                links.update(h for h in re.findall(r'href="(/[^"#]*)"', nav))
        for href in sorted(links):
            assert c.get(href).status_code == 200, href
        assert {"/", "/deals", "/inventory", "/testing", "/sales", "/reports/income", "/scan", "/notifications",
                "/settings/fliptrack", "/reports/overview", "/bulk-buys", "/locations", "/inventory/reconcile",
                "/settings/fliptrack/bench", "/reports/tax", "/ledger", "/mileage", "/testing/scan", "/issues",
                "/settings", "/data", "/jobs"} <= links, links
        assert not links & set(EBAY) and "/logout" not in links and "/account" not in links
        for a in ("orbit.css", "sky.js", "fonts/OrbitUI.woff", "fonts/OrbitMono.woff"):
            assert c.get(f"/ft-static/{a}").status_code == 200, a

        def current(path):
            return re.findall(r'aria-current="true"><span>([^<]+)<', c.get(path).text)
        for path, want in (("/", "Home"), ("/deals/models", "Deals"), ("/settings/fliptrack/leads", "Deals"),
                           ("/inventory/reconcile", "Stock"), ("/settings/fliptrack/bench", "Bench"), ("/testing/scan", "Scan"),
                           (f"/testing/{ids['item']}", "Bench"), ("/ledger", "Books"), ("/reports/tax", "Books"),
                           ("/issues", "Alerts"), ("/settings", "Settings")):
            assert current(path) == [want], (path, current(path))

        # Home: the dashboard's numbers, the three columns, ?period= still the full report
        home = c.get("/").text
        for want in ("Profit this month", "Recent sales", "Deals waiting", "On the bench", "ITEMS IN STOCK", "Record sale",
                     "Add item", "Add lead", "/reports/overview", "EVGA RTX 3060 12GB", "RX 6700 XT", "1 lead to review",
                     "Corsair RM750"):
            assert want in home, want
        assert 'class="ot-ring-n">5<' in home
        assert "c_sales" in c.get("/?period=30d").text and "ot-hero" not in c.get("/?period=30d").text

        # eBay shown: its pages appear under Sales / Settings
        with SessionLocal() as db:
            settings.set_one(db, "FLIPTRACK_HIDE_EBAY", "false")
        for p in EBAY:
            assert c.get(p).status_code == 200, p
        assert 'href="/listings"' in c.get("/sales").text and 'href="/settings/ebay"' in c.get("/settings").text
        assert 'class="no-ebay"' not in c.get("/settings").text
        with SessionLocal() as db:
            settings.set_one(db, "FLIPTRACK_HIDE_EBAY", "true")
        assert 'class="no-ebay"' in c.get("/settings").text and c.get("/listings").status_code == 404

        # Deals: tabs, selection, panel
        buy, neg, skip, review = (ids["leads"][k] for k in ("buy", "negotiate", "skip", "review"))
        html = c.get(f"/deals?sel={neg}").text
        panel = html.split('<aside class="ot-panel"')[1]
        for want in ("MSI RTX 3070 Ventus", "OFFER", "WALK AWAY", "Expected resale", "Asking price", "Your time", "Risk",
                     "Expected profit", f"/deals/{neg}/buy", 'name="paid"', "Negotiating", ">Skip<", "Edit model",
                     'href="https://example.com/ad/negotiate" target="_blank"'):
            assert want in panel, want
        assert all(f"sel={x}" in html for x in (buy, neg, skip)) and f"sel={review}" not in html
        html = c.get("/deals?tab=review").text
        assert "Pick model" in html and "more than one" not in html and "bundle" in html
        token = csrf(c.get("/deals").text)

        # status actions keep the tab and selection; CSRF still enforced
        assert c.post(f"/deals/{neg}/status", data={"status": "skipped"}).status_code == 400
        back = f"/deals?tab=inbox&sel={neg}"
        for status in ("negotiating", "skipped"):
            r = c.post(f"/deals/{neg}/status", data={"_csrf": token, "status": status, "back": back}, follow_redirects=False)
            assert r.status_code == 303 and r.headers["location"] == back
        html = c.get(f"/deals?tab=skipped&sel={neg}").text
        assert "Back to inbox" in html
        c.post(f"/deals/{neg}/status", data={"_csrf": token, "status": "lead"})
        r = c.post(f"/deals/{buy}/buy", data={"_csrf": token, "paid": "140"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/inventory/")
        with SessionLocal() as db:
            lead = db.get(Lead, buy)
            assert lead.status == "bought" and db.get(Item, lead.item_id).cost == 140
            assert db.get(Lead, neg).status == "lead"
        assert "paid $140" in c.get("/deals?tab=bought").text

        # a long list: all 55 more leads listed
        from app.fliptrack import deals as DL
        with SessionLocal() as db:
            for n in range(55):
                DL.add_lead(db, {"title": f"Mystery part number {n}", "price": 10 + n})
        assert c.get("/deals?tab=review").text.count('class="ot-lead') - c.get("/deals?tab=review").text.count('class="ot-lead-') == 56

        # starfield switch (and saving doesn't reset the web-only settings)
        with SessionLocal() as db:
            settings.set_many(db, {"FLIPTRACK_THEME": "classic", "FLIPTRACK_SIMPLE_NAV": "false"})
        assert "sky.js" in c.get("/").text  # on by default
        assert "ot-hero" in c.get("/").text  # Home doesn't depend on the simple-menu setting
        html = c.get("/settings/fliptrack").text
        assert "FLIPTRACK_STARS" in html and "FLIPTRACK_THEME" not in html and "FLIPTRACK_SIMPLE_NAV" not in html
        form = {"_csrf": csrf(html), "FLIPTRACK_HIDE_EBAY": "on"}
        assert c.post("/settings/fliptrack/save", data=form).status_code == 200
        assert "sky.js" not in c.get("/").text and settings.get("FLIPTRACK_STARS") is False
        assert settings.get("FLIPTRACK_SIMPLE_NAV") is False and settings.get("FLIPTRACK_THEME") == "classic"
        c.post("/settings/fliptrack/save", data={**form, "FLIPTRACK_STARS": "on"})
        assert "sky.js" in c.get("/deals").text

        # sign-in on: bare pages wear the new style, the rail offers sign out
        from app import config
        config.AUTH_MODE = "local"
        try:
            setup = c.get("/setup")
            assert setup.status_code == 200 and "orbit.css" in setup.text and '<aside class="side">' not in setup.text
            r = c.post("/setup", data={"_csrf": csrf(setup.text), "username": "boss", "password": "password123",
                                       "password2": "password123"}, follow_redirects=False)
            assert r.status_code == 303  # flipdesk then sends first-run users to the eBay page
            home = c.get("/").text
            assert 'href="/logout"' in home and 'href="/account"' in c.get("/account").text
            c.get("/logout")
            login = c.get("/login").text
            assert "orbit.css" in login and '<aside class="side">' not in login
        finally:
            config.AUTH_MODE = "none"

    r = subprocess.run([sys.executable, os.path.abspath(__file__), "--web"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


if __name__ == "__main__":
    if WEB:
        check_web()
    else:
        main()
        print("test_ft_orbit: all checks passed")
