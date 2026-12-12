import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import pytest
import crypto_utils as crypto
from provisioning_session import ProvisioningSession, State


def _configurator_send(session: ProvisioningSession, pairing_pubkey_b64: str, creds: dict):
    """Helper that plays the configurator's role using the real crypto
    primitives, independent of provisioning_session.py's own key, to make
    sure the test is an honest two-party simulation and not just calling
    internal methods."""
    configurator = crypto.KeyPair.generate()
    device_pub = crypto.public_key_from_b64(pairing_pubkey_b64)
    session_key = crypto.derive_session_key(configurator.private_key, device_pub)
    envelope = crypto.encrypt_payload(session_key, creds)
    return session.receive_credentials(configurator.public_bytes_b64(), envelope)


def test_full_provisioning_flow_simulated():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    assert session.state == State.WAITING_FOR_CREDENTIALS
    assert pairing.ap_ssid.startswith("Teton-Setup-")
    assert len(pairing.ap_password) >= 10

    result = _configurator_send(
        session, pairing.pubkey_b64, {"ssid": "HospitalWing-Main", "password": "hunter2hunter2"}
    )

    assert result["status"] == "connected"
    assert session.state == State.CONNECTED
    assert session.status()["ip"] is not None


def test_receiving_credentials_before_start_raises():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    with pytest.raises(RuntimeError):
        _configurator_send(session, crypto.KeyPair.generate().public_bytes_b64(), {"ssid": "x", "password": "y"})


def test_garbled_envelope_moves_session_to_failed():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    configurator = crypto.KeyPair.generate()
    bad_envelope = {"nonce": "notbase64!!", "ciphertext": "alsobad"}

    with pytest.raises(Exception):
        session.receive_credentials(configurator.public_bytes_b64(), bad_envelope)

    assert session.state == State.FAILED


def test_pairing_response_never_exposes_private_key():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    session.start()
    response = session.pairing_response()
    assert set(response.keys()) == {"device_id", "pubkey", "pubkey_fp"}


def test_start_uses_the_real_ap_ip_instead_of_the_hardcoded_default(monkeypatch):
    """Regression test: start() used to always report the default
    192.168.4.1 in the QR/pairing info, even when NetworkManager had
    actually brought the hotspot up on a different address (commonly
    10.42.0.1), which is what broke the QR and the TLS cert on real
    hardware."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    monkeypatch.setattr(session._nm, "current_ip_address", lambda interface: "10.42.0.1")

    pairing = session.start()

    assert pairing.server_url == "https://10.42.0.1:8443"
