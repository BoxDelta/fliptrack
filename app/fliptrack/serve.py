"""The desktop service: FlipTrack on http, plus https for the phone camera when FLIPTRACK_HTTPS_PORT is set.

Both are served by this one process (so there is one scheduler and one database writer); the https side
skips the app's startup, which the http side has already run. The certificate authority is made once and
kept in CONFIG_DIR, so a phone only has to trust it once; the server certificate is renewed by itself
when this PC's LAN address changes or it is about to run out. No proxy, no sudo.

    python -m app.fliptrack.serve      # FLIPTRACK_HOST, FLIPTRACK_PORT, FLIPTRACK_HTTPS_PORT, FLIPTRACK_LAN_IP
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import ipaddress
import os
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_NAME = "FlipTrack Local Authority"


def lan_ip() -> str:
    own = os.environ.get("FLIPTRACK_LAN_IP", "").strip()
    if own:
        return own
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # picks the outgoing address; nothing is sent
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def _write_key(path: Path, key) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _builder(subject, issuer, public_key, days: int):
    now = dt.datetime.now(dt.timezone.utc)
    return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=days)))


def _usage(**on) -> x509.KeyUsage:
    names = ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
             "key_agreement", "key_cert_sign", "crl_sign", "encipher_only", "decipher_only")
    return x509.KeyUsage(**{n: on.get(n, False) for n in names})


def certificates(config_dir: Path, ip: str) -> tuple[Path, Path]:
    """(server certificate, server key) for this LAN address, making the authority on first use."""
    from .phone import CA_REL
    ca_crt, home = config_dir / CA_REL, config_dir / "https"
    ca_key_path, crt, key_path = home / "ca.key", home / "server.crt", home / "server.key"
    ca_crt.parent.mkdir(parents=True, exist_ok=True)
    if not (ca_crt.exists() and ca_key_path.exists()):
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca = (_builder(_name(CA_NAME), _name(CA_NAME), ca_key.public_key(), 3650)
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(_usage(key_cert_sign=True, crl_sign=True), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
              .sign(ca_key, hashes.SHA256()))
        _write_key(ca_key_path, ca_key)
        ca_crt.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        crt.unlink(missing_ok=True)
    ca = x509.load_pem_x509_certificate(ca_crt.read_bytes())
    address = x509.IPAddress(ipaddress.ip_address(ip))
    if crt.exists() and key_path.exists():
        old = x509.load_pem_x509_certificate(crt.read_bytes())
        names = old.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if address in names and old.not_valid_after_utc - dt.datetime.now(dt.timezone.utc) > dt.timedelta(days=30):
            return crt, key_path
    ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), None)
    key = ec.generate_private_key(ec.SECP256R1())
    alt = [address, x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]
    leaf = (_builder(_name("FlipTrack"), ca.subject, key.public_key(), 397)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_usage(digital_signature=True), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write_key(key_path, key)
    crt.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    return crt, key_path


async def serve() -> None:
    import uvicorn

    from .. import config

    host = os.environ.get("FLIPTRACK_HOST") or "127.0.0.1"
    port = int(os.environ.get("FLIPTRACK_PORT") or 8093)
    https_port = int(os.environ.get("FLIPTRACK_HTTPS_PORT") or 0)
    tls = None
    if https_port:
        ip = lan_ip()
        crt, key = certificates(Path(config.CONFIG_DIR), ip)
        os.environ["FLIPTRACK_HTTPS_URL"] = f"https://{ip}:{https_port}"  # label links and the phone page
        os.environ["FLIPTRACK_LAN_HTTP_URL"] = f"http://{ip}:{port}"

        class Follower(uvicorn.Server):  # the http server takes the signals
            @contextlib.contextmanager
            def capture_signals(self):
                yield

        tls = Follower(uvicorn.Config("app.main:app", host=host, port=https_port, lifespan="off",
                                      ssl_certfile=str(crt), ssl_keyfile=str(key)))
    main = uvicorn.Server(uvicorn.Config("app.main:app", host=host, port=port))
    first = asyncio.create_task(main.serve())
    if tls is None:
        return await first
    while not (main.started or first.done()):
        await asyncio.sleep(0.05)
    if first.done():
        return await first
    second = asyncio.create_task(tls.serve())
    await asyncio.wait({first, second}, return_when=asyncio.FIRST_COMPLETED)
    main.should_exit = tls.should_exit = True  # either one stopping ends both, so the service restarts whole
    await asyncio.gather(first, second)


if __name__ == "__main__":
    asyncio.run(serve())
