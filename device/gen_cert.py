"""
gen_cert.py

Generates a fresh self-signed TLS certificate for the device's local
HTTPS server. Run once per device (or per provisioning session, for
maximum freshness) before starting app.py.

This is NOT meant to be trusted the way a CA-issued certificate is. Its
only job is to give us an encrypted transport on top of which the real
trust check happens: the technician compares the key fingerprint shown in
the browser page against the fingerprint printed in the device's QR code
(see qr_display.py and provisioning_session.py). That out-of-band
comparison is what actually defeats a rogue access point pretending to be
the device; the TLS layer just stops casual network sniffing.
"""

from __future__ import annotations

import datetime
import ipaddress

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def generate_self_signed_cert(
    cert_path: str = "device.crt",
    key_path: str = "device.key",
    common_name: str = "teton-device.local",
    ip_address: str = "192.168.4.1",
):
    """Generate the cert's SAN for the AP's real gateway IP, not a guess.

    NetworkManager picks the hotspot's own gateway IP (commonly
    10.42.0.1, not the 192.168.4.1 this used to assume), so the caller
    should pass the address it actually got from the running AP. The
    192.168.4.1 default below only applies if nobody supplies one, kept
    for backward compatibility with direct, standalone calls.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.timezone.utc)

    san_entries = [x509.DNSName("teton-device.local"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_address)))

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(
            x509.SubjectAlternativeName(san_entries),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )

    with open(key_path, "wb") as f:
        f.write(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )

    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))

    print(f"Wrote {cert_path} and {key_path}", flush=True)


if __name__ == "__main__":
    generate_self_signed_cert()
