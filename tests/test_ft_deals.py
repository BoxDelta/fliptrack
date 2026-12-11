"""FlipTrack phase 4, deal inbox: catalog matching, ad parsing, scoring, intake (form + API), buy.

Run: .venv/bin/python tests/test_ft_deals.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from datetime import timedelta

D = tempfile.mkdtemp()
os.environ.update(DATA_DIR=f"{D}/data", CONFIG_DIR=f"{D}/config", AUTH_MODE="none")
os.environ.pop("FLIPTRACK_HIDE_EBAY", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def csrf(html: str) -> str:
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


MATCHES = {
    "EVGA RTX 3060 12GB XC": "RTX 3060 12GB", "rtx3060 8gb": "RTX 3060 8GB", "MSI GeForce RTX 3060Ti": "RTX 3060 Ti",
    "Sapphire Pulse RX 6700XT": "RX 6700 XT", "RX 7900 XTX Nitro": "RX 7900 XTX", "rx 7900xt": "RX 7900 XT",
    "Asus 4070 Ti Super": "RTX 4070 Ti Super", "RTX 4070 Ti": "RTX 4070 Ti", "4070 super": "RTX 4070 Super",
    "Ryzen 5 3600 with stock cooler": "Ryzen 5 3600", "Ryzen 5 7600": "Ryzen 5 7600", "RX 7600 8GB": "RX 7600",
    "Corsair Vengeance 16GB (2x8GB) DDR4 3600MHz": "DDR4 16GB kit", "32GB (2 x 16GB) DDR4 3200": "DDR4 32GB kit",
    "i5-12400F": "Core i5-12400", "Ryzen 7 5800X3D": "Ryzen 7 5800X3D", "Ryzen 7 5800X": "Ryzen 7 5800X",
}
REVIEW = {  # never guessed
    "1080p monitor 24in": "No catalog model", "650W PSU": "No catalog model",
    "Gaming PC RTX 3070 Ryzen 5 5600X": "bundle, whole PC", "WTB RTX 3080": "wanted ad",
    "RTX 3070 + Ryzen 5 3600": "more than one model", "Lenovo Legion laptop 3060": "whole PC",
}


def main():
    from app import settings
    from app.db import SessionLocal
    from app.fliptrack import deals as DL
    from app.fliptrack.models import CatalogModel, Lead
    from app.models import Item, Sale

    with TestClient(app) as c:
        with SessionLocal() as db:
            DL.ensure_catalog(db)
            DL.ensure_catalog(db)  # idempotent
            assert db.query(CatalogModel).count() == len(DL.SEED)
            m = DL.Matcher(db)
            for title, want in MATCHES.items():
                got = m.match(title)
                assert got.model and got.model.name == want, (title, got)
            for title, why in REVIEW.items():
                got = m.match(title)
                assert got.model is None and why in got.reason, (title, got.reason)

        # ---- parsing
        assert [DL.parse_price(t) for t in ("RTX 3070 - $350 obo", "asking 300", "Selling for 250 firm", "280$", "price: 1,200",
                                            "16GB DDR4 3200MHz", "4070 12GB", "$1,299.99")] == [350, 300, 250, 280, 1200, None, None, 1299.99]
        assert DL.url_key("https://www.Kijiji.ca/v-gpu/123/?ref=x#a") == DL.url_key("kijiji.ca/v-gpu/123") == "kijiji.ca/v-gpu/123"
        assert DL.title_key("  EVGA RTX-3060, 12GB!! ") == "evga rtx 3060 12gb"
        assert DL.check_pattern(r"\b3060\b") == "" and DL.check_pattern("(") != ""
        with SessionLocal() as db:
            settings.set_one(db, "FLIPTRACK_DEAL_TRAVEL", "Hamilton=20, St. Catharines=90")
            settings.invalidate()
        assert DL.parse_city("Pick up near downtown hamilton, cash only") == "Hamilton"
        assert DL.parse_city("Location: Oakville, ON") == "Oakville"
        assert DL.parse_city("great card") is None

        # ---- scoring (defaults: floor $40 / 30% ROI, fees 0, $0.30/km, $20/h, GPU 1 h and 10% risk)
        with SessionLocal() as db:
            gpu = db.query(CatalogModel).filter_by(name="RTX 3060 12GB").one()
            gpu.resale = 300
            db.commit()
            rules = DL.Rules.load()
            comps = DL.Comps(db, DL.Matcher(db))

            def sc(price, **kw):
                return DL.score(Lead(title="x", price=price, city="Hamilton", **kw), gpu, comps, rules)
            s = sc(150)
            # R 300 − risk 30 − time 20 − travel (20 km × 0.30 + 0.4 h × 20 = 14) = 236 before paying
            assert (s["resale"], round(s["risk"]), round(s["time_cost"]), round(s["travel"]), round(s["net"])) == (300, 30, 20, 14, 236), s
            assert s["confidence"] == "low" and "manual value" in s["resale_from"]
            assert s["walk"] == 180  # min(236 − 40, 236 / 1.3 = 181.5) rounded down to $5
            assert (s["verdict"], round(s["profit"]), s["offer"]) == ("buy", 86, 125), s
            assert (sc(220)["verdict"], sc(220)["offer"]) == ("negotiate", 150)
            assert sc(400)["verdict"] == "skip"
            assert sc(None)["verdict"] == "negotiate" and sc(None)["profit"] is None
            assert round(sc(150, km=100)["travel"]) == 70  # lead's own km beats the city list
            assert sc(150, resale_override=500)["resale"] == 500
            # selling fees come off the resale price
            settings.set_one(db, "FLIPTRACK_DEAL_FEE_PCT", "13")
            settings.invalidate()
            assert round(DL.score(Lead(title="x", price=150, city="Hamilton"), gpu, comps, DL.Rules.load())["fees"]) == 39
            settings.set_one(db, "FLIPTRACK_DEAL_FEE_PCT", "0")
            settings.invalidate()
            # no sales and no manual value: can't score
            cpu = db.query(CatalogModel).filter_by(name="Ryzen 5 3600").one()
            assert DL.score(Lead(title="x", price=80), cpu, comps, rules)["verdict"] == "needs_value"

            # comps: your own sales of the model; 3+ = good confidence, median price
            from app.util import utcnow
            now = utcnow()
            for i, (title, price) in enumerate((("MSI RTX 3060 12GB Ventus", 280), ("Zotac 3060 12GB", 330),
                                                ("Gaming PC with 3060", 900), ("rtx 3060 12gb", 310))):
                it = Item(title=title, status="sold", quantity=1, cost=100)
                db.add(it)
                db.flush()
                db.add(Sale(marketplace="Kijiji", order_id=f"o{i}", item_id=it.id, sale_date=now - timedelta(days=i), sale_price=price))
            db.add(Sale(marketplace="Kijiji", order_id="cx", title="RTX 3060 12GB", sale_date=now, sale_price=50, status="cancelled"))
            db.add(Sale(marketplace="Kijiji", order_id="old", title="RTX 3060 12GB", sale_date=now - timedelta(days=500), sale_price=50))
            db.commit()
            comps = DL.Comps(db, DL.Matcher(db))
            assert sorted(comps.of(gpu.id)) == [280, 310, 330]  # not the PC, the cancelled sale or the old one
            s = DL.score(Lead(title="x", price=150, city="Hamilton"), gpu, comps, rules)
            assert (s["resale"], s["confidence"]) == (310, "good") and "median of your 3 sales" in s["resale_from"]

        # ---- pages
        for url in ("/deals", "/deals?tab=review", "/deals/new", "/deals/models", "/settings/fliptrack/leads"):
            assert c.get(url).status_code == 200, url
        assert ">Deal inbox<" in c.get("/").text or "Deal inbox" in c.get("/").text
        assert "No leads yet" in c.get("/deals").text

        # ---- quick-add form: from typed fields, and from a pasted ad
        html = c.get("/deals/new").text
        r = c.post("/deals/new", data={"_csrf": csrf(html), "title": "EVGA RTX 3060 12GB", "price": "150", "city": "Hamilton",
                                       "url": "https://www.kijiji.ca/v-gpu/111", "source": "Kijiji"}, follow_redirects=False)
        good = int(r.headers["location"].rsplit("/", 1)[1])
        page = c.get(f"/deals/{good}").text
        # R is now the median of your 3 sales (310): 246 left before paying → walk away above min(206, 189.2) → $185
        assert "Offer <b>$125.00</b>, walk away above <b>$185.00</b>" in page, re.findall(r"Offer.*", page)
        assert "Lead added." in page and "Buy: add to inventory" in page and "median of your 3 sales" in page
        html = c.get("/deals/new").text
        c.post("/deals/new", data={"_csrf": csrf(html), "body": "Sapphire RX 6700 XT 12GB\nAsking $260, pick up in St. Catharines\nworks great"})
        html = c.get("/deals/new").text
        c.post("/deals/new", data={"_csrf": csrf(html), "title": "RTX 3070 + Ryzen 5 3600 combo", "price": "450"})
        html = c.get("/deals/new").text
        r = c.post("/deals/new", data={"_csrf": csrf(html), "title": "", "body": ""}, follow_redirects=True)
        assert "needs a title" in r.text
        with SessionLocal() as db:
            amd = db.query(Lead).filter(Lead.title.like("Sapphire%")).one()
            assert (amd.price, amd.city, amd.km, amd.model_id is not None) == (260, "St. Catharines", None, True)
            combo = db.query(Lead).filter(Lead.title.like("RTX 3070 +%")).one()
            assert combo.model_id is None

        # duplicates: same link, or same title within 30 days (price change noted)
        html = c.get("/deals/new").text
        r = c.post("/deals/new", data={"_csrf": csrf(html), "title": "Different words", "url": "kijiji.ca/v-gpu/111/?utm=x"}, follow_redirects=True)
        assert "Already in the inbox" in r.text
        html = c.get("/deals/new").text
        c.post("/deals/new", data={"_csrf": csrf(html), "title": "evga rtx-3060 12gb", "price": "140"})
        with SessionLocal() as db:
            assert db.query(Lead).count() == 3
            lead = db.get(Lead, good)
            assert lead.price == 140 and "price changed from $150 to $140" in lead.notes

        # ---- inbox: sorted by expected profit; review tab; low-confidence flag
        inbox = c.get("/deals").text
        assert inbox.index("EVGA RTX 3060") < inbox.index("Sapphire RX 6700 XT")  # 6700 XT has no value → no profit → last
        assert "No sales of RX 6700 XT yet" in inbox and "Needs a resale value" in inbox
        review = c.get("/deals?tab=review").text
        assert "RTX 3070 + Ryzen 5 3600 combo" in review and "bundle" in review and "Pick model" in review

        # pick the model by hand → leaves review; set a manual value → scored, flagged low confidence
        page = c.get(f"/deals/{combo.id}").text
        assert "Pick the model below" in page
        with SessionLocal() as db:
            rtx3070 = db.query(CatalogModel).filter_by(name="RTX 3070").one().id
        c.post(f"/deals/{combo.id}", data={"_csrf": csrf(page), "model_id": str(rtx3070), "price": "450", "resale_override": "520", "km": "10", "city": ""})
        with SessionLocal() as db:
            lead = db.get(Lead, combo.id)
            assert (lead.model_id, lead.model_locked, lead.resale_override, lead.km) == (rtx3070, True, 520, 10)
        assert "RTX 3070 + Ryzen 5 3600 combo" not in c.get("/deals?tab=review").text
        models = c.get("/deals/models").text
        c.post("/deals/models/%d" % amd.model_id, data={"_csrf": csrf(models), "name": "RX 6700 XT", "category": "GPU",
                                                       "pattern": r"\b(?:rx\s*-?)?6700\s*-?\s*xt\b", "resale": "330", "active": "1"})
        inbox = c.get("/deals").text
        assert "Low confidence: manual value (0 sales of your own)" in inbox

        # ---- catalog: bad regex refused; a new model re-matches review leads; delete sends leads back
        models = c.get("/deals/models").text
        r = c.post("/deals/models", data={"_csrf": csrf(models), "name": "Broken", "category": "GPU", "pattern": "(3060"}, follow_redirects=True)
        assert "Pattern error" in r.text
        html = c.get("/deals/new").text
        c.post("/deals/new", data={"_csrf": csrf(html), "title": "Corsair RM750x PSU", "price": "60"})
        with SessionLocal() as db:
            psu_lead = db.query(Lead).filter(Lead.title.like("Corsair RM750x%")).one()
            assert psu_lead.model_id is None
        models = c.get("/deals/models").text
        r = c.post("/deals/models", data={"_csrf": csrf(models), "name": "Corsair RM750x", "category": "PSU", "pattern": r"\brm\s*750\s*x\b", "resale": "95"}, follow_redirects=True)
        assert "1 lead(s) re-matched" in r.text
        assert "Corsair RM750x" in c.get("/deals/models?test=corsair+rm750x+gold").text and "✓" in c.get("/deals/models?test=corsair+rm750x+gold").text
        with SessionLocal() as db:
            new_model = db.query(CatalogModel).filter_by(name="Corsair RM750x").one()
            assert db.get(Lead, psu_lead.id).model_id == new_model.id
        models = c.get("/deals/models").text
        c.post(f"/deals/models/{new_model.id}", data={"_csrf": csrf(models), "name": "x", "pattern": "x", "delete": "1"})
        with SessionLocal() as db:
            assert db.get(Lead, psu_lead.id).model_id is None and db.get(CatalogModel, new_model.id) is None

        # ---- status and buy
        page = c.get(f"/deals/{psu_lead.id}").text
        c.post(f"/deals/{psu_lead.id}/status", data={"_csrf": csrf(page), "status": "skipped"})
        assert "Corsair RM750x" in c.get("/deals?tab=skipped").text
        page = c.get(f"/deals/{good}").text
        c.post(f"/deals/{good}/status", data={"_csrf": csrf(page), "status": "negotiating"})
        page = c.get(f"/deals/{good}").text
        r = c.post(f"/deals/{good}/buy", data={"_csrf": csrf(page), "paid": "130"}, follow_redirects=False)
        item_id = int(r.headers["location"].rsplit("/", 1)[1])
        item_page = c.get(f"/inventory/{item_id}").text
        assert "Bought for $130: added to inventory." in item_page
        with SessionLocal() as db:
            it = db.get(Item, item_id)
            lead = db.get(Lead, good)
            assert (it.title, it.cost, it.category, it.source, it.status) == ("EVGA RTX 3060 12GB", 130, "GPU", "Kijiji", "unlisted")
            assert "lead #%d" % good in it.notes and "kijiji.ca/v-gpu/111" in it.notes
            assert (lead.status, lead.paid, lead.item_id) == ("bought", 130, item_id)
        assert "EVGA RTX 3060 12GB" in c.get("/deals?tab=bought").text
        assert "Already bought" in c.post(f"/deals/{good}/buy", data={"_csrf": csrf(page), "paid": "1"}, follow_redirects=True).text
        assert "Enter what you paid" in c.post(f"/deals/{amd.id}/buy", data={"_csrf": csrf(page), "paid": ""}, follow_redirects=True).text
        assert c.get("/deals/99999").status_code == 404

        # ---- intake API
        api = "/api/leads"
        assert c.post(api, json={"title": "RTX 3080"}).status_code == 401  # no token made yet
        setup = c.get("/settings/fliptrack/leads").text
        assert "No token yet" in setup
        c.post("/settings/fliptrack/leads/token", data={"_csrf": csrf(setup)})
        tok = re.search(r"ftl_[\w-]+", c.get("/settings/fliptrack/leads").text).group(0)
        h = {"Authorization": f"Bearer {tok}"}
        assert c.post(api, json={"title": "RTX 3080"}, headers={"Authorization": "Bearer nope"}).status_code == 401
        assert c.post(api, content="not json", headers=h).status_code == 400
        assert c.post(api, json={"price": 5}, headers=h).status_code == 400
        r = c.post(api, json={"title": "EVGA RTX 3060 12GB XC Black", "price": 175, "city": "Hamilton", "url": "https://kijiji.ca/v-gpu/222", "source": "Kijiji"}, headers=h)
        assert r.status_code == 201, r.text
        j = r.json()
        assert (j["model"], j["verdict"], j["confidence"], j["created"]) == ("RTX 3060 12GB", "buy", "good", True), j
        assert (j["walk_away"], j["offer"], j["profit"]) == (185, 145, 70) and j["url"].endswith(f"/deals/{j['id']}")
        assert c.post(api, json={"title": "anything", "url": "https://www.kijiji.ca/v-gpu/222"}, headers=h).status_code == 200  # duplicate
        r = c.post(api, json={"leads": [{"body": "WTB RTX 4090"}, {"title": "Ryzen 7 5800X3D", "price": "$220"}, {"nope": 1}]}, headers=h)
        res = r.json()["results"]
        assert r.json()["created"] == 2 and res[0]["verdict"] == "review" and res[1]["verdict"] == "needs_value" and "error" in res[2]
        assert c.post(api, json={"leads": []}, headers=h).status_code == 400
        # the public path is only the API; the inbox still needs a login when sign-in is on
        from app import web
        assert web.is_public("/api/leads") and not web.is_public("/deals")

    print("ok: deal inbox")


if __name__ == "__main__":
    main()
