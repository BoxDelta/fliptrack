"""Phone & HTTPS: the LAN https address set up by tools/https-setup.sh, the local CA certificate a
phone trusts once (so its camera works on /testing/scan), and the address printed on item labels.

tools/https-setup.sh writes config/https/lan.env, which docker-compose.https.yml passes to the
FlipTrack container: FLIPTRACK_HTTPS_URL (https://<LAN IP>:8443) and FLIPTRACK_LAN_HTTP_URL.
Caddy keeps its CA under config/https/data, which FlipTrack sees under CONFIG_DIR.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
from pathlib import Path

import qrcode
import qrcode.image.svg

from .. import config, settings

CA_REL = Path("https/data/caddy/pki/authorities/local/root.crt")


def https_url() -> str:
    return (os.environ.get("FLIPTRACK_HTTPS_URL") or "").strip().rstrip("/")


def lan_http_url() -> str:
    return (os.environ.get("FLIPTRACK_LAN_HTTP_URL") or "").strip().rstrip("/")


def ca_path() -> Path:
    return config.CONFIG_DIR / CA_REL


def ca_pem() -> bytes | None:
    try:
        data = ca_path().read_bytes()
    except OSError:
        return None
    return data if b"BEGIN CERTIFICATE" in data else None


def fingerprint(pem: bytes) -> str:
    """SHA-256 fingerprint of a PEM certificate, AA:BB:… (what phones show in certificate details)."""
    m = re.search(rb"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", pem, re.S)
    if not m:
        return ""
    der = base64.b64decode(b"".join(m.group(1).split()))
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def label_base(request) -> str:
    """Address item labels link to: the Label link address setting, else the LAN https address,
    else the address this page was opened on. (flipdesk's PUBLIC_URL is the eBay callback address.)"""
    own = (settings.get("FLIPTRACK_LABEL_URL") or "").strip().rstrip("/")
    return own or https_url() or str(request.base_url).rstrip("/")


def qr_svg(data: str) -> str:
    """QR code as inline SVG, keeping the text as-is (labels.qr_svg upper-cases URLs)."""
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=1,
                      error_correction=qrcode.constants.ERROR_CORRECT_M)
    buf = io.BytesIO()
    img.save(buf)
    s = buf.getvalue().decode()
    return s[s.find("<svg"):]
