"""FlipTrack phase 3c: Phone & HTTPS page, the CA certificate download, label link address, Label link on items.

Run: .venv/bin/python tests/test_ft_phone.py
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import sys
import tempfile
from pathlib import Path

D = tempfile.mkdtemp()
os.environ.update(DATA_DIR=f"{D}/data", CONFIG_DIR=f"{D}/config", AUTH_MODE="none")
for k in ("FLIPTRACK_HTTPS_URL", "FLIPTRACK_LAN_HTTP_URL", "FLIPTRACK_LABEL_URL", "PUBLIC_URL"):
    os.environ.pop(k, None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from app import web  # noqa: E402
from app.main import app  # noqa: E402

# a real-looking PEM (the bytes don't need to be a valid certificate for these checks)
DER = b"0\x82\x01fliptrack-test-ca" * 8
PEM = b"-----BEGIN CERTIFICATE-----\n" + base64.encodebytes(DER) + b"-----END CERTIFICATE-----\n"


def csrf(html: str) -> str:
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


def main():
    from app.db import SessionLocal
    from app.fliptrack import phone as P
    from app.models import Item

    fp = P.fingerprint(PEM)
    assert fp == ":".join(re.findall("..", hashlib.sha256(DER).hexdigest().upper())), fp
    assert P.fingerprint(b"nope") == ""
    assert "/ft-https/" in web.PUBLIC_PATHS  # the phone downloads the CA before it can sign in

    with TestClient(app) as c:
        with SessionLocal() as db:
            it = Item(title="RTX 3070 FE", category="GPU", status="unlisted")
            db.add(it)
            db.commit()
            iid = it.id

        # the item page has a Label link
        assert f'href="/testing/labels?ids={iid}"' in c.get(f"/inventory/{iid}").text

        # not set up: setup steps, no certificate, labels use the address the page was opened on
        html = c.get("/settings/fliptrack/phone").text
        assert "bash tools/https-setup.sh" in html and "http://testserver/i/" not in html
        assert "<span class=\"mono\">http://testserver</span>/i/" in html, re.findall(r"Labels printed now link to.{0,80}", html)
        assert c.get("/ft-https/fliptrack-ca.crt").status_code == 404
        assert 'href="/settings/fliptrack/phone"' in c.get("/settings/fliptrack").text

        # set up (what tools/https-setup.sh + Caddy leave behind)
        os.environ.update(FLIPTRACK_HTTPS_URL="https://192.168.1.72:8443", FLIPTRACK_LAN_HTTP_URL="http://192.168.1.72:8080")
        ca = Path(f"{D}/config") / P.CA_REL
        ca.parent.mkdir(parents=True)
        ca.write_bytes(PEM)
        html = c.get("/settings/fliptrack/phone").text
        assert "http://192.168.1.72:8080/ft-https/fliptrack-ca.crt" in html and fp in html
        assert "https://192.168.1.72:8443/testing/scan" in html and html.count("<svg") >= 2
        assert "Certificate Trust Settings" in html and "CA certificate" in html
        r = c.get("/ft-https/fliptrack-ca.crt")
        assert r.status_code == 200 and r.content == PEM and r.headers["content-type"] == "application/x-x509-ca-cert"
        assert "fliptrack-ca.crt" in r.headers["content-disposition"]

        # labels now link to the LAN https address…
        class Req:
            base_url = "http://localhost:8080/"
        assert P.label_base(Req) == "https://192.168.1.72:8443"
        # …unless the Label link address setting says otherwise
        html = c.get("/settings/fliptrack").text
        assert 'name="FLIPTRACK_LABEL_URL"' in html
        form = {"_csrf": csrf(html), "FLIPTRACK_LABEL_URL": "https://fliptrack.lan/"}
        for name in re.findall(r'name="(FLIPTRACK_[A-Z_]+)"', html):
            if name != "FLIPTRACK_LABEL_URL":
                m = re.search(rf'name="{name}"[^>]*value="([^"]*)"', html)
                form.setdefault(name, m.group(1) if m else "")
        assert c.post("/settings/fliptrack/save", data=form, follow_redirects=False).status_code in (302, 303)
        from app import settings
        settings.invalidate()
        assert P.label_base(Req) == "https://fliptrack.lan"
        assert "<span class=\"mono\">https://fliptrack.lan</span>/i/" in c.get("/settings/fliptrack/phone").text

        # the label page remembers the last size
        assert '<option value="2x1-1" selected>' in c.get(f"/testing/labels?ids={iid}").text
        r = c.get(f"/testing/labels?ids={iid}&layout=4x2-1")
        assert "ft_label_layout=4x2-1" in r.headers.get("set-cookie", "")
        assert '<option value="4x2-1" selected>' in c.get(f"/testing/labels?ids={iid}").text
        assert c.get(f"/testing/labels.pdf?ids={iid}").status_code == 200

    print("ok")


if __name__ == "__main__":
    main()
