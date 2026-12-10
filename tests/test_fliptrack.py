"""FlipTrack phase 1: branding, Terminal theme, hiding eBay features.

Run:  python tests/test_fliptrack.py
"""
from __future__ import annotations

import os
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


def set_ft(c, html, theme, hide):
    data = {"_csrf": csrf(html), "FLIPTRACK_THEME": theme}
    if hide:
        data["FLIPTRACK_HIDE_EBAY"] = "on"
    r = c.post("/settings/fliptrack/save", data=data, follow_redirects=False)
    assert r.status_code == 303, r.status_code
    settings.invalidate()


def main():
    from app.fliptrack.hooks import is_ebay_path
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

        page = c.get("/settings/fliptrack")
        assert page.status_code == 200 and "FLIPTRACK_HIDE_EBAY" in page.text

        # turn eBay back on + classic theme
        set_ft(c, page.text, "classic", hide=False)
        html = c.get("/").text
        assert "/ft-static/terminal.css" not in html and "eBay listings" in html
        assert c.get("/listings").status_code == 200
        assert "sync_orders" in scheduler.next_runs() and "relist" in scheduler.next_runs()

        # and off again
        set_ft(c, html, "terminal", hide=True)
        assert "relist" not in scheduler.next_runs()
        assert c.get("/automations").status_code == 404
    print("ok")


if __name__ == "__main__":
    main()
