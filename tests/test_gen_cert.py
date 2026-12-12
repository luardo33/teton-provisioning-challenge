import os
import sys
import tempfile

from cryptography import x509

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import gen_cert


def _san_ips(cert_path: str) -> set[str]:
    cert = x509.load_pem_x509_certificate(open(cert_path, "rb").read())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return {str(name.value) for name in san if isinstance(name, x509.IPAddress)}


def test_default_call_still_covers_192_168_4_1():
    with tempfile.TemporaryDirectory() as d:
        cert_path = os.path.join(d, "device.crt")
        key_path = os.path.join(d, "device.key")
        gen_cert.generate_self_signed_cert(cert_path, key_path)
        assert _san_ips(cert_path) == {"192.168.4.1", "127.0.0.1"}


def test_san_uses_the_real_ip_passed_in():
    """Regression test: the cert used to hardcode 192.168.4.1 regardless of
    what NetworkManager actually assigned the hotspot (commonly
    10.42.0.1), so a technician's browser would warn about a certificate
    that did not even cover the address it was connecting to."""
    with tempfile.TemporaryDirectory() as d:
        cert_path = os.path.join(d, "device.crt")
        key_path = os.path.join(d, "device.key")
        gen_cert.generate_self_signed_cert(cert_path, key_path, ip_address="10.42.0.1")
        ips = _san_ips(cert_path)
        assert "10.42.0.1" in ips
        assert "192.168.4.1" not in ips
        assert "127.0.0.1" in ips
