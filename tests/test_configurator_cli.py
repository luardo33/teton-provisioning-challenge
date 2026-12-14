import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "configurator_cli"))

import requests

import configurator_cli


def _run_main(argv, pair_json, provision_status_code, status_sequence):
    """Drives configurator_cli.main() with requests.get/post mocked out,
    so this never touches the network, a real device, or stdin."""
    pair_resp = MagicMock(status_code=200)
    pair_resp.json.return_value = pair_json
    pair_resp.raise_for_status = MagicMock()

    provision_resp = MagicMock(status_code=provision_status_code, text="")

    get_calls = {"responses": list(status_sequence)}

    def fake_get(url, **kwargs):
        if url.endswith("/api/pair"):
            return pair_resp
        item = get_calls["responses"].pop(0)
        if isinstance(item, Exception):
            raise item
        resp = MagicMock(status_code=200)
        resp.json.return_value = item
        return resp

    with patch.object(sys, "argv", ["configurator_cli.py", *argv]), patch(
        "configurator_cli.requests.get", side_effect=fake_get
    ), patch("configurator_cli.requests.post", return_value=provision_resp), patch(
        "configurator_cli.time.sleep"
    ):
        return configurator_cli.main()


def _base_argv():
    return [
        "--url", "https://127.0.0.1:8443",
        "--ssid", "Bunkeren",
        "--wifi-password", "hunter2",
        "--insecure", "--yes",
    ]


def _pair_payload():
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    import base64

    pub = X25519PrivateKey.generate().public_key().public_bytes_raw()
    return {
        "device_id": "teton-aaaa1111",
        "pubkey": base64.urlsafe_b64encode(pub).decode("ascii"),
        "pubkey_fp": "AAAA-BBBB-CCCC-DDDD",
    }


def test_reports_success_once_status_reaches_connected():
    code = _run_main(
        _base_argv(),
        _pair_payload(),
        provision_status_code=200,
        status_sequence=[{"state": "connecting"}, {"state": "connected", "ip": "10.42.0.7"}],
    )
    assert code == 0


def test_survives_a_dropped_connection_mid_poll_instead_of_crashing():
    """Regression test: the device tears down its own setup network to
    join the real one, which used to crash this CLI with an uncaught
    requests exception on the very next poll. A transient drop followed
    by the real answer must not crash, and must still report the
    outcome."""
    code = _run_main(
        _base_argv(),
        _pair_payload(),
        provision_status_code=200,
        status_sequence=[
            requests.exceptions.ConnectionError("boom"),
            requests.exceptions.ConnectionError("boom"),
            {"state": "connected", "ip": "10.42.0.7"},
        ],
    )
    assert code == 0


def test_no_pin_argument_exists_at_all(capsys):
    """Regression test for feature/button-instead-of-pin: this CLI used
    to require --pin (or a blocking input() prompt for it) before
    --yes could be used for scripted/CI runs at all. With the PIN
    requirement dropped (see device/app.py,
    device/provisioning_session.py), --pin is not a recognized
    argument any more, and must fail argparse's own way (exit code 2,
    "unrecognized arguments" on stderr), not this tool's old
    no-one-to-prompt message."""
    with patch.object(
        sys,
        "argv",
        ["configurator_cli.py", *_base_argv(), "--pin", "482917"],
    ), pytest.raises(SystemExit) as exc_info:
        configurator_cli.main()
    assert exc_info.value.code == 2
    assert "unrecognized arguments: --pin" in capsys.readouterr().err


def test_yes_with_no_pin_option_works_fine():
    """--yes used to require --pin to avoid hanging on a blocking
    input(). With no PIN step at all on this branch, --yes alone must
    work without any special-casing."""
    code = _run_main(
        _base_argv(),
        _pair_payload(),
        provision_status_code=200,
        status_sequence=[{"state": "connected", "ip": "10.42.0.7"}],
    )
    assert code == 0


def test_reports_ambiguous_outcome_instead_of_crashing_when_connection_never_returns(capsys):
    responses = [requests.exceptions.ConnectionError("boom")] * 40
    code = _run_main(
        _base_argv(), _pair_payload(), provision_status_code=200, status_sequence=responses
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "Lost connection" in out
