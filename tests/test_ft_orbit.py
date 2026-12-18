"""FlipTrack desktop UI (FLIPTRACK_UI=orbit): frame, every page, rail links, Home, Deals, starfield switch.
Also that the web UI (no FLIPTRACK_UI) is left alone (run in a second process).

Run: .venv/bin/python tests/test_ft_orbit.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin

WEB = "--web" in sys.argv
PARITY = "--parity" in sys.argv  # redesigned pages vs the web ones, in its own data directory
DUMP = "--dump" in sys.argv  # web UI: print the pages named on stdin (used by --parity)
D = os.environ["FT_PARITY_DIR"] if DUMP else tempfile.mkdtemp()
os.environ.update(DATA_DIR=f"{D}/data", CONFIG_DIR=f"{D}/config", AUTH_MODE="none")
os.environ.pop("FLIPTRACK_HIDE_EBAY", None)
os.environ.pop("FLIPTRACK_UI", None)
if not (WEB or DUMP):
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


# ---------- parity: nothing on a redesigned page is lost against the web template

VOID = {"input", "img", "br", "hr", "meta", "link", "source", "wbr"}


def frame(tag: str, a: dict) -> bool:
    """The navigation frame, which differs on purpose."""
    cls = (a.get("class") or "").split()
    return (tag == "aside" and "side" in cls) or (tag == "header" and "mtop" in cls) or \
        (tag == "nav" and bool({"ft-bottom", "ft-tabs", "ot-sections"} & set(cls)))


class Page(HTMLParser):
    """Forms (with their fields), links and script hooks of a page's content."""

    def __init__(self, html: str, at: str = "/"):
        super().__init__()
        self.at = at  # relative links ("?tab=x") are compared as the address they lead to
        self.stack, self.skip = [], None
        self.forms, self.links, self.hooks, self.by_id, self.loose = [], set(), set(), {}, []
        self.form = self.field = self.option = None
        self.feed(html)
        for owner, f in self.loose:  # <button form="id">
            self.by_id[owner]["fields"].add(f)

    def handle_starttag(self, tag, attrs):
        a = {k: v if v is not None else "" for k, v in attrs}
        if tag not in VOID:
            self.stack.append(tag)
        if self.skip is None and frame(tag, a):
            self.skip = len(self.stack)
        if self.skip is not None:
            return
        for k, v in a.items():
            if k.startswith(("data-", "on")) and k != "data-nav-toggle":
                self.hooks.add((k, " ".join(v.split())))
            elif k == "id":
                self.hooks.add(("id", v))
        if tag == "a" and "href" in a:
            href = a["href"]
            self.links.add((href if href.startswith("#") else urljoin(self.at, href), a.get("target", "")))
        elif tag == "form":
            self.form = {"to": (a.get("method", "get").lower(), a.get("action", "(same page)")), "fields": set(),
                         "attrs": {(k, v) for k, v in a.items() if k in ("enctype", "target", "data-confirm")}}
            self.forms.append(self.form)
            if a.get("id"):
                self.by_id[a["id"]] = self.form
        elif tag in ("input", "select", "textarea", "button"):
            kind = a.get("type", "submit" if tag == "button" else "text") if tag in ("input", "button") else tag
            value = "*" if a.get("name") == "_csrf" else a.get("value", "")
            f = [a.get("name", ""), kind, value,
                 tuple(sorted((k, a[k]) for k in ("required", "checked", "disabled", "formaction", "formtarget", "list",
                                                  "accept", "min", "max", "step") if k in a))]
            if tag in ("select", "textarea"):
                self.field = f + [[]]
            elif f[0] or a.get("formaction") or kind not in ("submit", "button"):
                self._add(a, tuple(f))
        elif tag == "option" and self.field:
            self.option = [a.get("value"), "selected" in a, ""]

    def _add(self, a, f):
        if a.get("form"):
            self.loose.append((a["form"], f))
        elif self.form:
            self.form["fields"].add(f)

    def handle_data(self, data):
        if self.option:
            self.option[2] += data
        elif self.field and self.field[1] == "textarea":
            self.field[4].append(data)

    def handle_endtag(self, tag):
        if self.skip is None:
            if tag == "option" and self.option:
                value, selected, text = self.option
                self.field[4].append((text.strip() if value is None else value, selected))
                self.option = None
            elif tag in ("select", "textarea") and self.field:
                name, kind, value, flags, body = self.field
                body = "".join(body) if kind == "textarea" else tuple(body)
                self._add({}, (name, kind, value, flags, body))
                self.field = None
            elif tag == "form":
                self.form = None
        if tag in self.stack:
            while self.stack.pop() != tag:
                pass
            if self.skip is not None and len(self.stack) < self.skip:
                self.skip = None


def lost(web: Page, ours: list[Page]) -> list[tuple]:
    """What the web page offers that none of our renderings of it does."""
    out = []
    for f in web.forms:
        same = [g for p in ours for g in p.forms if g["to"] == f["to"]]
        if not same:
            out.append(("form", f["to"]))
            continue
        out += [("field", f["to"], x) for x in f["fields"] - set().union(*(g["fields"] for g in same))]
        out += [("form attribute", f["to"], x) for x in f["attrs"] - set().union(*(g["attrs"] for g in same))]
    out += [("link", x) for x in web.links - set().union(*(p.links for p in ours))]
    out += [("hook", x) for x in web.hooks - set().union(*(p.hooks for p in ours))]
    return out


SELECT_ALL = ("onclick", "document.querySelectorAll('.pick').forEach(c=>c.checked=this.checked)")


def allowed(path: str, miss: tuple, html: str) -> bool:
    """Intentional differences. Keep each one narrow and say why."""
    # Shelves with none to list: an empty state replaces the table, so no "select all" box for zero rows.
    if path.startswith("/locations") and 'class="pick"' not in html and \
            miss in (("hook", SELECT_ALL), ("field", ("get", "/locations/labels"), ("", "checkbox", "", ()))):
        return True
    # Intake setup: the desktop feed is its own timer, so there is no n8n workflow to download.
    if path == "/settings/fliptrack/leads" and miss == ("link", ("/settings/fliptrack/leads/n8n-workflow.json", "")):
        return True
    # Item page: "change" opened the shelf form with an inline onclick; the page's own script now does it
    # from the #setloc link (which is still there and still checked).
    if re.fullmatch(r"/inventory/\d+", path) and miss == ("hook", ("onclick", "document.getElementById('setloc').open=true")):
        return True
    # Deals: a row opens the side panel (/deals?tab=&sel=) instead of linking to the lead; the panel links to it.
    # The panel's Negotiating / Skip form returns to the same tab *and selection*.
    if path.startswith("/deals") and miss[0] == "field" and miss[2][0] == "back":
        return True
    # Home lists the four latest sales, the web one eight; "View all" leads to the rest.
    if path == "/" and miss[0] == "link" and re.fullmatch(r"/sales/\d+", miss[1][0]) and 'href="/sales">View all' in html:
        return True
    # FlipTrack settings: theme and simple menu are web-only settings (the desktop page has Starfield instead).
    if path == "/settings/fliptrack":
        web_only = ("FLIPTRACK_THEME", "FLIPTRACK_SIMPLE_NAV")
        if miss[0] == "field" and miss[2][0] in web_only or miss in [("hook", ("id", f"f_{k}")) for k in web_only]:
            return True
    # Two-factor setup: each sign-in gets its own new secret, so the authenticator link differs.
    if path == "/account/mfa" and miss[0] == "link" and miss[1][0].startswith("otpauth:"):
        return True
    # Test item page: "Copy" for the listing line was an inline onclick; app.js's data-copy does it now.
    if re.fullmatch(r"/testing/\d+(\?.*)?", path) and miss[0] == "hook" and miss[1][0] == "onclick" \
            and "'ft-listing'" in miss[1][1]:
        return 'data-copy="ft-listing"' in html
    return False


def rich(db) -> dict:
    """seed() plus every state the redesigned pages branch on."""
    from app import config
    from app.fliptrack import deals as DL
    from app.fliptrack.models import ItemDetail, ItemStage, TestRun
    from app.models import BulkBuy, Expense, Item, ItemEvent, JobRun, Listing, Location, MileageEntry, Sale
    from app.util import utcnow

    ids = seed(db)
    today, now = date.today(), utcnow()
    first = db.get(Item, ids["item"])
    (config.DATA_DIR / "uploads" / "items").mkdir(parents=True, exist_ok=True)
    (config.DATA_DIR / "uploads" / "items" / "p.png").write_bytes(b"png")
    first.photo, first.sku, first.condition, first.brand = "items/p.png", "GPU-1", "Used", "EVGA"
    first.source, first.notes, first.status, first.min_price = "Kijiji", "Two fans\nbox included", "listed", 200
    first.relist_enabled, first.current_ebay_item_id = True, "111222333444"
    db.add(ItemDetail(item_id=first.id, serial="21-P5-3657-KR"))
    db.add(ItemStage(item_id=first.id, stage="ready"))
    db.add(TestRun(item_id=first.id, kind="gpu", passed=True, max_temp_c=71, source="bench", run_at=now,
                   log_path="x.log", results_json=json.dumps({"checks": {"driver": True, "stress": True}})))
    db.add(ItemEvent(item_id=first.id, kind="note", detail="Cleaned and repasted"))
    db.add(Listing(item_id=first.id, ebay_item_id="111222333444", title=first.title, price=250, status="active",
                   start_time=now, promoted=True, watch_count=3))
    lot = db.get(BulkBuy, ids["lot"])
    lot.source, lot.notes = "Craigslist", "One owner"
    spare = Location(code="L0002", name="Closet bin", description="Upstairs")
    db.add(spare)
    db.flush()
    sold = Item(title="Sold 1070", category="GPU", cost=60, status="sold", quantity=1, quantity_sold=1,
                bulk_buy_id=lot.id, location_id=spare.id, storage_location=spare.name, purchase_date=today)
    off = Item(title="Dead board", status="written_off", quantity=1, written_off_at=today)
    nocost = Item(title="Mystery box", status="unlisted", quantity=3)
    db.add_all([sold, off, nocost])
    db.flush()
    db.add(Sale(marketplace="Kijiji", order_id="rich-1", title=sold.title, item_id=sold.id, sale_price=150,
                sale_date=now, status="completed", source="manual"))
    # one lead in each state the Deals page shows
    for key, title, price, status in (("talking", "Zotac RTX 3070", 220, "negotiating"), ("passed", "PNY RTX 3060 12GB", 280, "skipped"),
                                      ("novalue", "Sapphire RX 6600 XT", 120, "lead"), ("done", "Gigabyte RTX 3060 12GB", 140, "lead")):
        lead, _ = DL.add_lead(db, {"title": title, "price": price, "url": f"https://example.com/ad/{key}"})
        lead.status = status
        ids["leads"][key] = lead.id
    # the test bench: each stage, one item left untested, a failed run with everything the page can show
    bench = {t: db.query(Item).filter_by(title=t).one() for t in ("OptiPlex 5060", "2x8GB DDR4", "RX 6600 MSI")}
    for it, stage in zip(bench.values(), ("testing", "repair", "parts")):
        db.add(ItemStage(item_id=it.id, stage=stage))
    (config.DATA_DIR / "test_logs").mkdir(parents=True, exist_ok=True)
    (config.DATA_DIR / "test_logs" / "x.log").write_text("log line", encoding="utf-8")
    db.add(TestRun(item_id=bench["2x8GB DDR4"].id, kind="ram", passed=False, source="manual", run_at=now,
                   results_json=json.dumps({"checks": {"detected": True, "memtest": False, "drives_smart": "n/a"},
                                            "readings": {"size_gb": 16, "speed_mts": 3200}, "fail_reasons": ["memtest errors"],
                                            "model": "Kingston", "host": "bench-pc", "tool": "memtester",
                                            "serial_mismatch": "Item has S/N A, the test read B", "note": "one stick bad"})))
    # books, alerts and job runs: a row of each, so their edit / delete controls render
    (config.DATA_DIR / "uploads" / "receipts").mkdir(parents=True, exist_ok=True)
    (config.DATA_DIR / "uploads" / "receipts" / "r.png").write_bytes(b"png")
    expense = Expense(expense_date=today, category="Supplies", amount=18.5, description="Bags", vendor="Staples",
                      receipt="receipts/r.png")
    trip = MileageEntry(trip_date=today, miles=22, purpose="Pickup", start_location="Vernon", end_location="Kelowna",
                        round_trip=True)
    db.add_all([expense, trip, JobRun(job="backup", started=now, finished=now, status="error", message="disk full")])
    db.flush()
    ids.update(expense=expense.id, trip=trip.id)
    db.commit()
    done = db.get(DL.Lead, ids["leads"]["done"])
    DL.buy(db, done, 140)
    db.commit()
    ids.update(item=first.id, sold=sold.id, off=off.id, nocost=nocost.id, spare=spare.code, shelf_id=first.location_id,
               unplaced=db.query(Item).filter_by(title="Corsair RM750").one().id)
    return ids


def parity_pages(ids: dict) -> list[str]:
    lists = ["/", "/inventory", "/inventory?status=sold", "/inventory?status=all&q=zzz", "/inventory?missing=cost",
             "/inventory/new", "/inventory/quick-edit", "/inventory/quick-edit?missing=&status=all", "/bulk-buys",
             "/locations", "/locations?q=zzz", "/inventory/reconcile",
             "/inventory/reconcile?submitted=1&scope=stock&sort=title&unplaced=1",
             "/deals", "/deals?tab=review", "/deals?tab=bought", "/deals?tab=skipped"]
    if not ids:
        return lists
    items = [ids[k] for k in ("item", "sold", "off", "nocost", "unplaced")]
    return lists + [f"/inventory/{i}" for i in items] + [f"/inventory/{i}/edit" for i in items] + [
        f"/inventory/new?bulk={ids['lot']}", f"/bulk-buys/{ids['lot']}", f"/locations/{ids['shelf']}",
        f"/locations/{ids['shelf']}?put=1", f"/locations/{ids['shelf']}?q=Cor", f"/locations/{ids['spare']}",
        f"/locations/labels?ids={ids['shelf_id']}", "/locations/labels?all=1&layout=4x6-1"]


def bench_pages(ids: dict, admin: bool) -> list[str]:
    """Test queue, test item pages, labels, both scanners (all scan modes) and, for admins, bench setup."""
    lists = ["/testing", "/testing/scan", "/scan", "/scan?mode=put"]
    lists += [f"/testing?stage={s}" for s in ("untested", "testing", "ready", "repair", "parts")]
    if admin:
        lists.append("/settings/fliptrack/bench")
    if not ids:
        return lists
    bench = [ids[k] for k in ("item", "unplaced", "nocost", "sold")] + ids["bench"]
    return lists + [f"/testing/{i}" for i in bench] + [
        f"/testing/{ids['nocost']}?kind=psu", f"/testing/{ids['item']}?kind=storage",
        f"/scan?mode=item&item={ids['item']}", f"/scan?mode=item&item={ids['unplaced']}",
        f"/testing/labels?ids={ids['item']}", f"/testing/labels?pick={ids['item']}&pick={ids['unplaced']}&copies=8&skip=1&layout=2x1-1"]


def report_pages(ids: dict, ebay: bool) -> list[str]:
    """Sales, Books, Alerts, Settings, the full report and the Deals subpages (phase 4)."""
    out = ["/reports/overview", "/reports/overview?period=30d", "/sales", "/sales?period=all&q=zzz", "/sales/new",
           "/reports/income", "/reports/tax", "/reports/tax?method=cash", "/ledger", "/mileage", "/notifications",
           "/issues", "/settings", "/settings?tab=about", "/settings?tab=users", "/settings?tab=alerts",
           "/settings?tab=tax", "/settings?tab=system", "/settings?tab=auth", "/settings?tab=oidc",
           "/settings/fliptrack", "/settings/fliptrack/phone", "/settings/fliptrack/leads", "/data", "/jobs",
           "/deals/new", "/deals/models", "/deals/models?try_title=RTX+3070", "/privacy"]
    if ebay:
        out += ["/listings", "/automations", "/settings/ebay"]
    if ids:
        out += [f"/sales/{ids['sale']}", f"/ledger?edit={ids['expense']}", f"/mileage?edit={ids['trip']}"]
        out += [f"/deals/{i}" for i in ids["leads"].values()]
    return out


def sign_in(c, user: str | None):
    """AUTH_MODE=local and a signed-in non-admin ("" = signed out), or back to no sign-in (None = admin)."""
    from app import config

    c.cookies.clear()
    config.AUTH_MODE = "none" if user is None else "local"
    if user:
        r = c.post("/login", data={"_csrf": csrf(c.get("/login").text), "username": user, "password": "password123"},
                   follow_redirects=False)
        assert r.status_code == 303, r.status_code


def compare(c, ids: dict, ebay: bool, user: str | None = None, paths: list[str] | None = None) -> int:
    if paths is None:
        paths = bench_pages(ids, not user)
        if not user:
            paths = parity_pages(ids) + report_pages(ids, ebay) + paths
    env = {**os.environ, "FT_PARITY_DIR": D}
    env.pop("FLIPTRACK_UI", None)
    r = subprocess.run([sys.executable, os.path.abspath(__file__), "--dump"], input=json.dumps({"user": user, "paths": paths}),
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    web = json.loads(r.stdout.rsplit("\n@@pages@@\n", 1)[1])
    problems, checked = [], 0
    for path in paths:
        theirs = Page(web[path], path)
        urls = [path]
        if ids and path.startswith("/deals"):  # the panel shows one lead at a time: all selections together
            join = "&" if "?" in path else "?"
            urls += [f"{path}{join}sel={i}" for i in ids["leads"].values()]
        ours = []
        for u in urls:
            res = c.get(u)
            assert res.status_code == 200, (u, res.status_code)
            assert "built-in method" not in res.text, u  # {{ row.items }} on a dict
            ours.append(Page(res.text, u))
        checked += len(theirs.forms) + len(theirs.links) + len(theirs.hooks)
        miss = lost(theirs, ours)
        if path.startswith("/deals"):
            every = set().union(*(p.links for p in ours))
            miss = [m for m in miss if not (m[0] == "link" and re.fullmatch(r"/deals/\d+", m[1][0]) and m[1] in every)]
        problems += [(path, ebay, m) for m in miss if not allowed(path, m, res.text)]
    assert not problems, "lost in the desktop UI:\n" + "\n".join(map(repr, problems))
    return checked


def check_parity():
    from app import settings
    from app.db import SessionLocal

    with TestClient(app) as c:
        from app.models import Item, User
        from app.util import hash_password

        with SessionLocal() as db:  # an admin already exists, so /setup doesn't take over
            db.add_all([User(username="boss", password_hash=hash_password("password123")),
                        User(username="helper", password_hash=hash_password("password123"), is_admin=False)])
            db.commit()
        total = 0
        for ids in ({}, None):  # an empty database first, then every state
            if ids is None:
                with SessionLocal() as db:
                    ids = rich(db)
                    ids["bench"] = [db.query(Item).filter_by(title=t).one().id
                                    for t in ("OptiPlex 5060", "2x8GB DDR4", "RX 6600 MSI")]
            for hide in (True, False):
                with SessionLocal() as db:
                    settings.set_one(db, "FLIPTRACK_HIDE_EBAY", "true" if hide else "false")
                total += compare(c, ids, not hide)
        # no bench token yet (above), then with one; as admin and as a non-admin
        for token in ("", "ftb_test"):
            with SessionLocal() as db:
                settings.set_one(db, "FLIPTRACK_BENCH_TOKEN", token)
            settings.invalidate()
            for user in (None, "helper"):
                sign_in(c, user)
                total += compare(c, ids, False, user)
            sign_in(c, None)
        assert "ftb_test" in c.get("/settings/fliptrack/bench").text
        # account and two-factor setup (signed in), sign-in page (signed out)
        for user, paths in (("boss", ["/account", "/account/mfa"]), ("", ["/login"])):
            sign_in(c, user)
            total += compare(c, ids, False, user, paths)
        sign_in(c, "boss")
        for p in ("/account", "/account/mfa"):
            assert "classList.add('ot-nopk')" in c.get(p).text, p  # no passkey buttons in the app window
        sign_in(c, None)
        # recovery codes only show after a POST: the override must be the web page minus its emoji
        for name, web, ours in (("recovery_codes.html", "templates", " \U0001F389"),
                                ("ft_settings.html", "fliptrack/templates", "\U0001F4F1 ")):
            a = open(os.path.join(ROOT, "app", web, name), encoding="utf-8").read()
            b = open(os.path.join(ROOT, "app", "fliptrack", "templates_orbit", name), encoding="utf-8").read()
            assert a.replace(ours, "") == b, name

        # bench and scan screens: no emoji, the scripts' element ids, and both scanners named in the rail
        for p in bench_pages(ids, True):
            html = c.get(p).text
            assert not re.search("[\U0001F000-\U0001FAFF\u2600-\u27BF]", html), p
            for href, name in (("/scan", "Shelf scan"), ("/testing/scan", "Test scan")):
                assert re.search(f'href="{href}" class="ot-sub[^"]*"><span>{name}<', html), (p, name)
        for p, names in (("/scan", "scanbox video scanmsg torch flip photo manual manualcode scanerr ot-nocam otscan"),
                         ("/testing/scan", "scanbox video scanmsg q ot-nocam otscan")):
            html = c.get(p).text
            assert "/static/jsQR.js" in html and all(f'id="{n}"' in html for n in names.split()), p
        # the comparison really sees things
        item = Page(c.get(f"/inventory/{ids['item']}").text)
        assert ("post", f"/inventory/{ids['item']}/delete") in [f["to"] for f in item.forms]
        assert lost(item, [Page("<main></main>")]) and not lost(item, [item])
        assert total > 500, total

        # title first, then the section tabs
        for p, title in (("/inventory", ">Items</h1>"), ("/bulk-buys", ">Lots</h1>"), ("/sales", "</h1>")):
            html = c.get(p).text
            assert html.index(title) < html.index('class="ot-sections"'), p
        # the item page's tabs have their panes, and everything is in the served HTML
        html = c.get(f"/inventory/{ids['item']}").text
        for name in ("overview", "tests", "sales", "history"):
            assert f'href="#{name}"' in html and f'data-pane="{name}"' in html, name
        for want in ("21-P5-3657-KR", "71°C max", "Cleaned and repasted", "Kelowna tower", f"--item {ids['item']}"):
            assert want in html, want
        # the label page's sheet is the same as the web one; only screen styles and button text differ
        a, b = (open(os.path.join(ROOT, "app", *p, "labels_print.html"), encoding="utf-8").read()
                for p in (("templates",), ("fliptrack", "templates_orbit")))
        assert a[a.index('<div class="sheets">'):a.index('<div class="tips')] in b
        assert a[a.index("<style>"):a.index("</style>")] in b


def dump():
    job = json.load(sys.stdin)
    paths = job["paths"]
    with TestClient(app) as c:
        sign_in(c, job["user"])
        out = {}
        for p in paths:
            r = c.get(p)
            assert r.status_code == 200 and "orbit.css" not in r.text, (p, r.status_code)
            out[p] = r.text
    print("\n@@pages@@\n" + json.dumps(out))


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
        # the Lots "Items" column shows a number (r.items printed the dict method)
        assert "built-in method" not in c.get("/bulk-buys").text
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


def walk(c) -> tuple[set[str], set[str]]:
    """Everything reachable by clicking from Home: addresses linked (or GET forms) and POST form targets."""
    todo, seen, links, posts = ["/"], {}, set(), set()
    while todo:
        url = todo.pop()
        kind = re.sub(r"\d+", "N", url)
        seen[kind] = seen.get(kind, 0) + 1
        if seen[kind] > 3:
            continue
        r = c.get(url)
        if "text/html" not in r.headers.get("content-type", ""):
            continue
        html = r.text
        found = [urljoin(url, h.replace("&amp;", "&")) for h in re.findall(r'<a\b[^>]*?\shref="([^"#][^"]*)"', html)]
        for tag in re.findall(r"<form\b[^>]*>", html):
            action = re.search(r'action="([^"]*)"', tag)
            action = urljoin(url, action.group(1)) if action else url.split("?")[0]
            (posts if 'method="post"' in tag else links).add(action)
        for h in found:
            links.add(h)
            if h.startswith("/") and not h.startswith(("/logout", "/data/export", "/data/sample", "/data/backups")):
                todo.append(h)
    return ({re.sub(r"/(\d+|L\d+)(?=[/?.]|$)", "/N", u) for u in links},
            {re.sub(r"/\d+(?=/|$)", "/N", u.split("?")[0]) for u in posts})


# The feature map: what must be one or more clicks from Home (admin, signed in, eBay hidden).
FEATURES = (
    "/reports/overview", "/deals?tab=review", "/deals?tab=bought", "/deals?tab=skipped", "/deals/N", "/deals/new",
    "/deals/models", "/settings/fliptrack/leads", "/inventory", "/inventory/new", "/inventory/quick-edit",
    "/inventory/N", "/inventory/N/edit", "/bulk-buys", "/bulk-buys/N", "/locations", "/locations/N",
    "/locations/labels", "/inventory/reconcile", "/inventory/reconcile.pdf", "/testing", "/testing/N",
    "/testing/labels", "/settings/fliptrack/bench", "/scan", "/testing/scan", "/sales", "/sales/new", "/sales/N",
    "/reports/income", "/reports/tax", "/ledger", "/mileage", "/notifications", "/issues", "/settings/fliptrack",
    "/settings/fliptrack/phone", "/settings", "/settings?tab=users", "/settings?tab=about", "/settings?tab=auth", "/settings?tab=alerts", "/settings?tab=tax", "/settings?tab=system",
    "/settings?tab=oidc",
    "/data", "/data/export/inventory.csv", "/data/export-all.json.gz", "/jobs", "/account", "/account/mfa",
)
ACTIONS = (
    "/deals/N", "/deals/N/buy", "/deals/N/status", "/deals/new", "/deals/models", "/inventory/quick-edit",
    "/inventory/new", "/inventory/N/edit", "/inventory/N/delete", "/inventory/N/writeoff", "/inventory/N/note",
    "/inventory/N/merge", "/sales/new", "/sales/N/edit", "/sales/N/delete", "/ledger/save", "/ledger/N/delete",
    "/mileage/save", "/mileage/N/delete", "/notifications/read", "/settings/fliptrack/save",
    "/data/import/inventory", "/data/restore", "/data/backup-now", "/account/password",
)


def check_features(c):
    links, posts = walk(c)
    missing = [f for f in FEATURES if f not in links and not any(u.startswith(f + "?") for u in links)]
    assert not missing, ("not reachable from Home", missing, sorted(links))
    assert not set(ACTIONS) - posts, ("no form for", set(ACTIONS) - posts, sorted(posts))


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

    for mode in ("--web", "--parity"):
        r = subprocess.run([sys.executable, os.path.abspath(__file__), mode], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
    r = subprocess.run([sys.executable, os.path.abspath(__file__), "--walk"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def check_walk():
    from app import config
    from app.db import SessionLocal
    from app.models import User
    from app.util import hash_password

    with TestClient(app) as c:
        with SessionLocal() as db:
            db.add(User(username="boss", password_hash=hash_password("password123")))
            db.commit()
            rich(db)
        sign_in(c, "boss")
        try:
            check_features(c)
        finally:
            config.AUTH_MODE = "none"


if __name__ == "__main__":
    if DUMP:
        dump()
    elif PARITY:
        check_parity()
    elif WEB:
        check_web()
    elif "--walk" in sys.argv:
        check_walk()
    else:
        main()
        print("test_ft_orbit: all checks passed")
