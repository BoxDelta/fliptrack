"""Settings → FlipTrack → Phone & HTTPS (admin, under /settings) and the CA certificate download.

/ft-https/fliptrack-ca.crt is public (in web.PUBLIC_PATHS): the phone fetches it over plain http
before it trusts the https address, and isn't signed in yet. It is only the CA's public
certificate; the private key never leaves config/https/data.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from ...web import render
from .. import phone as P

router = APIRouter()
CA_FILE = "/ft-https/fliptrack-ca.crt"


@router.get("/settings/fliptrack/phone")
def phone_page(request: Request):
    pem = P.ca_pem()
    https, http = P.https_url(), P.lan_http_url()
    ca_url = f"{http}{CA_FILE}" if http else ""
    scan_url = f"{https}/testing/scan" if https else ""
    return render(request, "ft_phone.html", {
        "https": https, "pem": bool(pem), "fingerprint": P.fingerprint(pem) if pem else "",
        "ca_url": ca_url, "ca_qr": P.qr_svg(ca_url) if ca_url and pem else "",
        "scan_url": scan_url, "scan_qr": P.qr_svg(scan_url) if scan_url else "",
        "label_base": P.label_base(request), "on_https": request.url.scheme == "https"})


@router.get(CA_FILE)
def ca_cert():
    pem = P.ca_pem()
    if pem is None:
        raise HTTPException(404, "HTTPS isn't set up yet (run tools/https-setup.sh on the FlipTrack PC).")
    return Response(pem, media_type="application/x-x509-ca-cert",
                    headers={"Content-Disposition": 'attachment; filename="fliptrack-ca.crt"'})
