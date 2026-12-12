import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import pytest

import app as app_module
import crypto_utils as crypto
from provisioning_session import ProvisioningSession, State


@pytest.fixture
def client():
    # app.py keeps a single module-level session; give each test a fresh
    # one instead of sharing state (and leftover session._error) across
    # tests via the same global instance.
    app_module.session = ProvisioningSession(interface="wlan0", simulate=True)
    app_module.app.testing = True
    return app_module.app.test_client()


def test_decrypt_failure_does_not_leak_the_raw_exception_to_the_client(client):
    """Regression test: api_provision used to return str(exc) straight to
    whoever is connected to the setup AP. A garbled envelope must get a
    safe, generic message back, with the real detail only in the log."""
    session = app_module.session
    session.start()
    # A real, well-formed configurator public key, so the request gets
    # past parsing and actually reaches the decrypt step this test cares
    # about; it is the ciphertext/nonce that is garbage here.
    configurator_pubkey = crypto.KeyPair.generate().public_bytes_b64()

    resp = client.post(
        "/api/provision",
        json={
            "configurator_pubkey": configurator_pubkey,
            "envelope": {"nonce": "notbase64!!", "ciphertext": "alsobad"},
        },
    )

    assert resp.status_code == 400
    body = resp.get_json()
    assert "error" in body
    # The safe message set by provisioning_session.py for a decrypt
    # failure, not any library-internal exception text.
    assert body["error"] == "Could not decrypt credentials. Check the pairing code and retry."
    assert session.state == State.FAILED


def test_out_of_order_request_gets_a_generic_message_not_an_internal_one(client):
    """A request that arrives while the session is in a state that does
    not accept credentials (e.g. a previous attempt is still CONNECTING)
    must not surface the internal state name or any other implementation
    detail to the client."""
    session = app_module.session
    session.start()
    session.state = State.CONNECTING  # simulate an attempt already in flight

    resp = client.post(
        "/api/provision",
        json={"configurator_pubkey": "not-a-real-key", "envelope": {"nonce": "x", "ciphertext": "y"}},
    )

    assert resp.status_code == 400
    body = resp.get_json()
    assert "connecting" not in body["error"].lower()
    assert body["error"] == "Could not process the request. Check the pairing code and try again."


# -- captive-portal startup: must never be able to take the real HTTPS
# server down with it


def test_run_captive_app_swallows_a_bind_failure(caplog):
    """A bind failure (no root, port already taken) happens inside the
    background thread's target function, not at Thread.start(); it must
    be caught there and logged, never left to crash that thread (which
    would otherwise just print an unhandled traceback, not take the
    process down, but also not say anything useful)."""

    class _FakeApp:
        def run(self, **kwargs):
            raise OSError("Permission denied")

    with caplog.at_level("WARNING", logger="teton.app"):
        app_module._run_captive_app(_FakeApp(), "0.0.0.0", 80)  # must not raise

    assert "Could not start captive-portal HTTP listener" in caplog.text


def test_start_captive_portal_is_a_no_op_when_disabled_via_env(monkeypatch, caplog):
    monkeypatch.setattr(app_module, "CAPTIVE_PORT", 0)
    fresh_session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = fresh_session.start()

    with caplog.at_level("INFO", logger="teton.app"):
        app_module._start_captive_portal("0.0.0.0", pairing, pairing.server_url)

    assert "disabled" in caplog.text.lower()
