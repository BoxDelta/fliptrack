"""FlipTrack phase 2, local selling: categories, sale presets, serial numbers.

Run: .venv/bin/python tests/test_ft_local.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile

D = tempfile.mkdtemp()
os.environ.update(DATA_DIR=f"{D}/data", CONFIG_DIR=f"{D}/config", AUTH_MODE="none")
os.environ.pop("FLIPTRACK_HIDE_EBAY", None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from app import settings  # noqa: E402
from app.main import app  # noqa: E402


def csrf(html: str) -> str:
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


def item_form(html, **kw):
    data = {"_csrf": csrf(html), "title": "RTX 3060 12GB", "quantity": "1", "cost": "180", "category": "GPU",
            "relist_enabled": "on", "reprice_enabled": "on", "promote_enabled": "on"}  # hidden inputs while eBay is hidden
    data.update(kw)
    return data


def main():
    from app.db import SessionLocal
    from app.fliptrack import local
    from app.fliptrack.models import ItemDetail
    from app.models import Item, Sale
    from app.services import reports

    with TestClient(app) as c:
        # categories offered on the item form; serial field present; eBay automation card hidden
        html = c.get("/inventory/new").text
        assert 'list="ft-categories"' in html and '<option value="GPU">' in html and '<option value="Whole PC">' in html
        assert 'name="ft_serial"' in html and "Automation for this item" not in html
        assert 'type="hidden" name="relist_enabled" value="on"' in html

        # create with a serial
        r = c.post("/inventory/new", data=item_form(html, ft_serial=" SN-ABC123 "), follow_redirects=False)
        assert r.status_code == 303, r.text
        iid = int(r.headers["location"].rsplit("/", 1)[1])
        with SessionLocal() as db:
            assert db.get(ItemDetail, iid).serial == "SN-ABC123"
            assert db.get(Item, iid).category == "GPU"
            assert local.find_by_serial(db, "abc1") == [iid]
        page = c.get(f"/inventory/{iid}").text
        assert "S/N" in page and "SN-ABC123" in page and "· GPU" in page

        # "Save & add another" also stores the serial of the item just created
        r = c.post("/inventory/new", data=item_form(html, title="i5-12400", category="CPU", ft_serial="CPU-9", again="1"),
                   follow_redirects=False)
        assert r.headers["location"].startswith("/inventory/new")
        with SessionLocal() as db:
            cpu = db.query(Item).filter_by(title="i5-12400").one()
            assert db.get(ItemDetail, cpu.id).serial == "CPU-9"

        # edit: serial shown, changed, cleared; eBay automation flags kept while hidden
        edit = c.get(f"/inventory/{iid}/edit").text
        assert 'value="SN-ABC123"' in edit and 'name="relist_enabled" value="on"' in edit
        c.post(f"/inventory/{iid}/edit", data=item_form(edit, ft_serial="SN-NEW", relist_enabled="on",
                                                        reprice_enabled="on", promote_enabled="on"))
        with SessionLocal() as db:
            assert db.get(ItemDetail, iid).serial == "SN-NEW" and db.get(Item, iid).reprice_enabled is True
        c.post(f"/inventory/{iid}/edit", data=item_form(edit, ft_serial=""))
        with SessionLocal() as db:
            assert db.get(ItemDetail, iid).serial is None
        # no serial field in the post (e.g. an old form) leaves it alone
        c.post(f"/inventory/{iid}/edit", data=item_form(edit, ft_serial="KEEP"))
        c.post(f"/inventory/{iid}/edit", data=item_form(edit))
        with SessionLocal() as db:
            assert db.get(ItemDetail, iid).serial == "KEEP"
        # deleting the item removes its detail row (FK cascade)
        r = c.post(f"/inventory/{cpu.id}/delete", data={"_csrf": csrf(edit)}, follow_redirects=False)
        with SessionLocal() as db:
            assert db.get(Item, cpu.id) is None and db.get(ItemDetail, cpu.id) is None

        # sale presets: local marketplaces first, buttons on Record a sale
        assert reports.MARKETPLACES[:4] == ["Facebook Marketplace", "Kijiji", "Craigslist", "Cash"], reports.MARKETPLACES
        assert reports.MARKETPLACES[-1] == "Other" and "eBay" in reports.MARKETPLACES
        assert len(reports.MARKETPLACES) == len({m.lower() for m in reports.MARKETPLACES})
        sale = c.get(f"/sales/new?item={iid}").text
        for name in ("Facebook Marketplace", "Kijiji", "Craigslist", "Cash"):
            assert f'data-ft-preset="{name}"' in sale, name
            assert f"<option >{name}</option>" in sale or f"<option selected>{name}</option>" in sale, name
        r = c.post("/sales/new", data={"_csrf": csrf(sale), "marketplace": "Kijiji", "title": "RTX 3060 12GB",
                                        "quantity": "1", "sale_price": "260", "marketplace_fees": "0",
                                        "sale_date": "2026-12-01", "status": "completed", "item_id": f"#{iid} RTX"},
                   follow_redirects=False)
        assert r.status_code == 303, r.text
        with SessionLocal() as db:
            s = db.query(Sale).filter_by(marketplace="Kijiji").one()
            assert s.item_id == iid and round(s.net_profit, 2) == 80.0
        sid = s.id
        assert "<option selected>Kijiji</option>" in c.get(f"/sales/{sid}").text  # edit form keeps it

        # presets are editable: a fee % and a new name
        fs = c.get("/settings/fliptrack").text
        assert "FLIPTRACK_SALE_PRESETS" in fs and "FLIPTRACK_CATEGORIES" in fs
        r = c.post("/settings/fliptrack/save", data={
            "_csrf": csrf(fs), "FLIPTRACK_THEME": "terminal", "FLIPTRACK_SIMPLE_NAV": "on", "FLIPTRACK_HIDE_EBAY": "on",
            "FLIPTRACK_CATEGORIES": "GPU, Server", "FLIPTRACK_SALE_PRESETS": "Kijiji=0, Swap meet=5%, broken"},
            follow_redirects=False)
        assert r.status_code == 303
        settings.invalidate()
        assert local.sale_presets() == [{"name": "Kijiji", "fee_pct": 0.0}, {"name": "Swap meet", "fee_pct": 5.0},
                                        {"name": "broken", "fee_pct": 0.0}]
        assert "Swap meet" in reports.MARKETPLACES
        sale = c.get("/sales/new").text
        assert 'data-ft-preset="Swap meet" data-fee="5.0"' in sale and "· 5.0%" in sale
        assert '<option value="Server">' in c.get("/inventory/new").text
    print("ok")


if __name__ == "__main__":
    main()
