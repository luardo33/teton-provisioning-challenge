import dataclasses
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import pytest
import crypto_utils as crypto
import provisioning_session
from provisioning_session import ProvisioningSession, State


def _configurator_send(session: ProvisioningSession, pairing_pubkey_b64: str, creds: dict):
    """Helper that plays the configurator's role using the real crypto
    primitives, independent of provisioning_session.py's own key, to make
    sure the test is an honest two-party simulation and not just calling
    internal methods. Binds the envelope to session.device_id, same as
    app.js/configurator_cli.py do, since receive_credentials() now
    requires that to match for decryption to succeed."""
    configurator = crypto.KeyPair.generate()
    device_pub = crypto.public_key_from_b64(pairing_pubkey_b64)
    session_key = crypto.derive_session_key(configurator.private_key, device_pub)
    envelope = crypto.encrypt_payload(session_key, creds, associated_data=session.device_id.encode())
    return session.receive_credentials(configurator.public_bytes_b64(), envelope)


def _wait_for_state(session: ProvisioningSession, target_states, timeout_s: float = 3.0):
    """receive_credentials() now finishes the actual network switch on a
    background thread, so tests that care about the final outcome have
    to wait for it rather than checking session.state right away."""
    deadline = time.time() + timeout_s
    while session.state not in target_states and time.time() < deadline:
        time.sleep(0.02)


def test_full_provisioning_flow_simulated():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    assert session.state == State.WAITING_FOR_CREDENTIALS
    assert pairing.ap_ssid.startswith("Teton-Setup-")
    assert len(pairing.ap_password) >= 10

    result = _configurator_send(
        session, pairing.pubkey_b64, {"ssid": "HospitalWing-Main", "password": "hunter2hunter2"}
    )

    # receive_credentials() returns right away now: the actual network
    # switch runs in the background, specifically so this response is
    # never stuck trying to travel over an AP the device is about to
    # tear down (see provisioning_session.py's docstring for why).
    assert result == {"status": "connecting"}

    _wait_for_state(session, {State.CONNECTED, State.FAILED})

    assert session.state == State.CONNECTED
    assert session.status()["ip"] is not None


def test_connected_event_is_set_only_on_an_actual_successful_join():
    """app.py's _exit_after_success waits on this event to know when it
    is safe to shut the process down. It must never fire early (before
    the join actually succeeds) and must never fire at all on a failed
    attempt, including one that is about to be retried, or the server
    would vanish out from under a technician who just mistyped a
    password."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()
    assert not session.connected_event.is_set()

    _configurator_send(session, pairing.pubkey_b64, {"ssid": "HospitalWing-Main", "password": "hunter2hunter2"})
    _wait_for_state(session, {State.CONNECTED, State.FAILED})

    assert session.state == State.CONNECTED
    assert session.connected_event.is_set()


def test_connected_event_stays_unset_after_a_failed_join(monkeypatch):
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    # Force the simulated join to fail, the same technique other tests
    # in this file use (see the NetworkManager.connect_to_network
    # monkeypatches elsewhere), without needing a real failure scenario
    # wired all the way through just for this one assertion.
    monkeypatch.setattr(session._nm, "connect_to_network", lambda *a, **k: False)

    _configurator_send(session, pairing.pubkey_b64, {"ssid": "HospitalWing-Main", "password": "wrongpassword"})
    _wait_for_state(session, {State.CONNECTED, State.FAILED})

    assert session.state == State.FAILED
    assert not session.connected_event.is_set()


def test_receive_credentials_returns_before_the_network_switch_finishes():
    """Regression test for the frozen-page bug: this used to block inside
    the request handler for the whole network switch, which on real
    hardware meant trying to send this very response over a connection
    the device had already torn down by the time it was ready to
    answer. It must return immediately instead."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    start = time.time()
    result = _configurator_send(session, pairing.pubkey_b64, {"ssid": "x", "password": "password"})
    elapsed = time.time() - start

    assert result == {"status": "connecting"}
    assert elapsed < 0.3

    _wait_for_state(session, {State.CONNECTED, State.FAILED})
    assert session.state == State.CONNECTED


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


def test_receive_credentials_rejects_an_ssid_that_is_only_whitespace():
    """The configurator form's "required" attribute only blocks a fully
    empty field, not one holding nothing but spaces, so this is the one
    place every submission path actually goes through and can be
    trusted to catch it."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    with pytest.raises(ValueError, match="can't be empty"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "   ", "password": "hunter2"})
    assert session.state == State.FAILED


def test_receive_credentials_rejects_a_password_that_is_only_whitespace():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    with pytest.raises(ValueError, match="can't be empty"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "   "})
    assert session.state == State.FAILED


# -- standards validation beyond "not empty": 802.11 SSID length and
# WPA-PSK password format (either an 8-63 character passphrase or a
# 64-character hex PSK), plus the keyfile-injection case: a password or
# ssid with a literal newline, which .strip() above never touches since
# it only trims the ends, not the middle. --------------------------------


def test_receive_credentials_rejects_an_ssid_over_32_bytes():
    """802.11 caps an SSID at 32 bytes. A too-long value must be
    rejected here rather than reaching nmcli and failing with a less
    clear error."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    with pytest.raises(ValueError, match="too long"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "A" * 33, "password": "hunter2hunter2"})
    assert session.state == State.FAILED


def test_receive_credentials_accepts_an_ssid_at_exactly_32_bytes():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    result = _configurator_send(session, pairing.pubkey_b64, {"ssid": "A" * 32, "password": "hunter2hunter2"})
    assert result == {"status": "connecting"}


def test_receive_credentials_rejects_a_password_shorter_than_8_characters():
    """A WPA-PSK passphrase is 8-63 characters; nmcli/wpa_supplicant
    would refuse anything shorter too, so catching it here gives a
    clearer message than a confusing join failure."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    with pytest.raises(ValueError, match="8-63 characters"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "short1"})
    assert session.state == State.FAILED


def test_receive_credentials_rejects_a_password_longer_than_63_characters():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    with pytest.raises(ValueError, match="8-63 characters"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "p" * 70})
    assert session.state == State.FAILED


def test_receive_credentials_accepts_a_64_character_hex_string_as_a_raw_psk():
    """Exactly 64 hex characters is the other credential format WPA-PSK
    defines: a raw PSK, not a passphrase. It must be accepted even
    though it is longer than the 63-character passphrase limit."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    raw_psk = "a1" * 32  # 64 hex characters
    result = _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": raw_psk})
    assert result == {"status": "connecting"}


def test_receive_credentials_rejects_a_64_character_password_that_is_not_hex():
    """64 characters is only valid as a raw hex PSK. A 64-character
    passphrase (not hex) fits neither credential format WPA-PSK defines
    and must be rejected, not silently accepted as if it were a PSK."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    not_hex_but_64_chars = "z" * 64
    with pytest.raises(ValueError, match="8-63 characters"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": not_hex_but_64_chars})
    assert session.state == State.FAILED


def test_receive_credentials_rejects_a_password_containing_a_newline():
    """The real risk this guards against: _write_target_connection_profile
    writes ssid/password straight into a NetworkManager keyfile (an
    INI-style format) with no escaping. A literal newline survives
    .strip() (which only trims the ends) and would let a crafted value
    inject new lines, and therefore new keys, into that 0600 root-owned
    connection profile. It must never reach that code at all."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    malicious_password = "hunter2\nkey-mgmt=none"
    with pytest.raises(ValueError, match="character that isn't allowed"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": malicious_password})
    assert session.state == State.FAILED


def test_receive_credentials_rejects_an_ssid_containing_a_newline():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    malicious_ssid = "Bunkeren\n[connection]\nid=evil"
    with pytest.raises(ValueError, match="character that isn't allowed"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": malicious_ssid, "password": "hunter2hunter2"})
    assert session.state == State.FAILED


def test_receive_credentials_trims_whitespace_before_joining(monkeypatch):
    """A leading or trailing space typed, or auto-inserted by a phone
    keyboard, into the SSID or password field must never reach nmcli as
    part of the value: network_manager.py's own _wait_for_ssid does an
    exact-match scan and would otherwise fail outright on a padded
    SSID, with a confusing network-level error instead of this being
    caught before the join is even attempted."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()
    seen = {}

    def record_and_succeed(interface, ssid, password, **kwargs):
        seen["ssid"] = ssid
        seen["password"] = password
        return True

    monkeypatch.setattr(session._nm, "connect_to_network", record_and_succeed)
    _configurator_send(session, pairing.pubkey_b64, {"ssid": "  Bunkeren  ", "password": " hunter22 "})
    _wait_for_state(session, {State.CONNECTED, State.FAILED})

    assert seen == {"ssid": "Bunkeren", "password": "hunter22"}


def test_credentials_encrypted_for_a_different_device_id_are_rejected():
    """The envelope is now bound to device_id as AES-GCM associated data.
    An envelope built for some other device_id must fail to decrypt here,
    even with an otherwise correct session key, the same way a tampered
    ciphertext does."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    configurator = crypto.KeyPair.generate()
    session_key = crypto.derive_session_key(
        configurator.private_key, crypto.public_key_from_b64(pairing.pubkey_b64)
    )
    envelope = crypto.encrypt_payload(
        session_key, {"ssid": "x", "password": "y"}, associated_data=b"some-other-device"
    )

    with pytest.raises(Exception):
        session.receive_credentials(configurator.public_bytes_b64(), envelope)
    assert session.state == State.FAILED


def test_pairing_response_never_exposes_private_key():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    session.start()
    response = session.pairing_response()
    assert set(response.keys()) == {"device_id", "pubkey", "pubkey_fp"}


def test_failed_join_restarts_the_ap_so_the_technician_can_retry(monkeypatch):
    """Regression test: a wrong password used to leave the session in
    FAILED forever, with the device's own AP already torn down and no
    way for the technician to even see the error, let alone retry
    without restarting the whole process. A failed join must bring the
    setup AP back up (same SSID) and accept a new submission."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    attempts = {"count": 0}

    def flaky_connect(interface, ssid, password, **kwargs):
        attempts["count"] += 1
        return attempts["count"] > 1  # first attempt fails, retry succeeds

    ap_restarts = []
    original_start_ap = session._nm.start_access_point

    def tracking_start_ap(config):
        ap_restarts.append(config.ssid)
        return original_start_ap(config)

    monkeypatch.setattr(session._nm, "connect_to_network", flaky_connect)
    monkeypatch.setattr(session._nm, "start_access_point", tracking_start_ap)

    _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "wrongpass"})
    _wait_for_state(session, {State.FAILED, State.CONNECTED})

    assert session.state == State.FAILED
    assert session.status()["error"]  # some message is reported
    assert ap_restarts == [pairing.ap_ssid]

    result = _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "rightpass"})
    assert result == {"status": "connecting"}

    _wait_for_state(session, {State.CONNECTED, State.FAILED})
    assert session.state == State.CONNECTED
    assert session.status()["error"] is None


def test_failed_join_error_never_names_the_real_ssid(monkeypatch):
    """GET /api/status reports self._error to anyone who can reach the
    device's setup AP. Naming the real facility ssid in that message,
    as it used to, would hand out the network name to anyone who got
    that far. The message must stay generic about which field was
    wrong."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()
    monkeypatch.setattr(session._nm, "connect_to_network", lambda *a, **k: False)

    _configurator_send(session, pairing.pubkey_b64, {"ssid": "HospitalWing-Main", "password": "wrongpass"})
    _wait_for_state(session, {State.FAILED, State.CONNECTED})

    assert session.state == State.FAILED
    assert "HospitalWing-Main" not in session.status()["error"]


def test_receive_credentials_rejected_while_an_attempt_is_already_in_flight():
    """The FAILED state is now accepted for a retry, but a session that
    is still CONNECTING (a previous submission's background thread has
    not finished yet) must still reject a second one."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()
    session.state = State.CONNECTING

    with pytest.raises(RuntimeError):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "x", "password": "y"})


def test_start_limits_the_ap_to_a_single_client(monkeypatch):
    """A physical-button confirmation (see docs/ARCHITECTURE.md) cannot
    say which of several connected phones it is meant to approve, so the
    AP must never allow more than one device to hold a lease at a time.
    This has to happen before start_access_point(), same timing
    constraint as prestage_captive_dns."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    calls = []
    monkeypatch.setattr(session._nm, "limit_ap_to_single_client", lambda: calls.append("limit"))

    session.start()

    assert calls == ["limit"]


def test_start_clears_a_stale_dhcp_lease_before_the_ap_comes_up(monkeypatch):
    """Real-hardware finding: remove_single_client_limit() only ever ran
    after a join attempt, as teardown. A process killed before reaching
    that point (a `kill -9` of a stuck process being the actual case,
    see docs/DEVELOPMENT_LOG.md) left a lease file behind that then
    blocked the very next fresh AP's only allowed DHCP slot. start() now
    clears it directly, before start_access_point(), the same timing
    constraint as prestage_captive_dns and limit_ap_to_single_client."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    calls = []
    monkeypatch.setattr(
        session._nm, "clear_stale_dhcp_lease", lambda interface: calls.append(interface)
    )

    session.start()

    assert calls == ["wlan0"]


def test_failed_join_reapplies_the_single_client_limit_around_the_retry(monkeypatch):
    """The retry restarts the AP with a fresh nmcli connection, and the
    hijack file we understood for the DNS fix applies here too: the
    limit must be written again before that new AP comes up, not just
    once at the very first start()."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    events = []
    monkeypatch.setattr(session._nm, "connect_to_network", lambda *a, **k: False)
    monkeypatch.setattr(session._nm, "limit_ap_to_single_client", lambda: events.append("limit"))

    _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "wrongpass"})
    _wait_for_state(session, {State.FAILED})

    assert session.state == State.FAILED
    assert events == ["limit"]


def test_successful_join_removes_the_single_client_limit(monkeypatch):
    """Mirrors disable_captive_dns's own teardown: once this device has
    joined the real network and given up its own AP for good, there is
    no AP left for the limit to apply to, and no reason to leave a stale
    file behind for the next session."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    calls = []
    monkeypatch.setattr(
        session._nm, "remove_single_client_limit", lambda interface: calls.append(interface)
    )

    _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "rightpass"})
    _wait_for_state(session, {State.CONNECTED, State.FAILED})

    assert session.state == State.CONNECTED
    assert calls == ["wlan0"]


def test_start_enables_captive_dns_for_the_real_ap_ip(monkeypatch):
    """The DNS hijack has to target whatever IP the AP actually ended up
    on, not a guessed default, same reasoning as the QR/cert fix above:
    a phone's captive-portal probe has to land on the real device."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    monkeypatch.setattr(session._nm, "current_ip_address", lambda interface: "10.42.0.1")

    calls = []
    monkeypatch.setattr(session._nm, "enable_captive_dns", lambda ip: calls.append(ip))

    session.start()

    assert calls == ["10.42.0.1"]


def test_failed_join_disables_then_rehijacks_dns_around_the_retry(monkeypatch):
    """stop_access_point() tears the hijack down with it (nothing should
    still answer DNS once the AP that served it is gone); restarting the
    AP for a retry must hijack again, for whatever IP that restarted AP
    actually gets."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    events = []
    monkeypatch.setattr(session._nm, "connect_to_network", lambda *a, **k: False)
    monkeypatch.setattr(session._nm, "disable_captive_dns", lambda: events.append("disable"))
    monkeypatch.setattr(session._nm, "enable_captive_dns", lambda ip: events.append(f"enable:{ip}"))
    monkeypatch.setattr(session._nm, "current_ip_address", lambda interface: "10.42.0.1")

    _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "wrongpass"})
    _wait_for_state(session, {State.FAILED})

    assert session.state == State.FAILED
    assert events == ["disable", "enable:10.42.0.1"]


def test_failed_join_skips_rehijack_if_the_restarted_ap_ip_is_unknown(monkeypatch, caplog):
    """Must degrade gracefully (warn, skip) rather than hijack DNS for a
    None/empty address if current_ip_address() comes back empty right
    after the AP restart, same caution as the original IP-discovery
    retry loop in start()."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    calls = []
    monkeypatch.setattr(session._nm, "connect_to_network", lambda *a, **k: False)
    monkeypatch.setattr(session._nm, "enable_captive_dns", lambda ip: calls.append(ip))
    monkeypatch.setattr(session._nm, "current_ip_address", lambda interface: None)

    with caplog.at_level("WARNING", logger="teton.session"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "wrongpass"})
        _wait_for_state(session, {State.FAILED})

    assert session.state == State.FAILED
    assert calls == []
    assert "captive-portal DNS hijack skipped" in caplog.text


#  -- PIN removal (feature/button-instead-of-pin): master's setup PIN
#  proved physical presence at the device because it never crossed the
#  network. On this branch the setup AP itself cannot come up without
#  someone physically holding the button for 3-6s (see
#  button_listener.py), which proves the same thing, so the PIN was
#  removed rather than kept redundant. These tests guard against it
#  quietly coming back.


def test_pairing_info_has_no_pin_field():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    assert not hasattr(pairing, "pin")
    assert "pin" not in {f.name for f in dataclasses.fields(pairing)}


def test_session_has_no_pin_for_testing_method():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    assert not hasattr(session, "pin_for_testing")


def test_receive_credentials_rejects_an_extra_positional_argument():
    """A caller (or a future edit) passing a third positional argument,
    the shape a reintroduced PIN check would take, must fail loudly
    with a TypeError rather than being silently accepted and ignored."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    configurator = crypto.KeyPair.generate()
    session_key = crypto.derive_session_key(
        configurator.private_key, crypto.public_key_from_b64(pairing.pubkey_b64)
    )
    envelope = crypto.encrypt_payload(
        session_key, {"ssid": "x", "password": "y"}, associated_data=session.device_id.encode()
    )

    with pytest.raises(TypeError):
        session.receive_credentials(configurator.public_bytes_b64(), envelope, "000000")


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


# -- provisioned marker: what lets systemd/teton-provisioning.service
# skip starting on every later boot once a device is already on the
# network (see ConditionPathExists= in the unit file)


def test_successful_join_writes_the_provisioned_marker(tmp_path, monkeypatch):
    marker_path = tmp_path / "provisioned"
    monkeypatch.setattr(provisioning_session, "PROVISIONED_MARKER_PATH", str(marker_path))

    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()
    _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "rightpass"})
    _wait_for_state(session, {State.CONNECTED, State.FAILED})

    assert session.state == State.CONNECTED
    assert marker_path.read_text().strip() == session.device_id


def test_a_failed_join_does_not_write_the_provisioned_marker(monkeypatch, tmp_path):
    marker_path = tmp_path / "provisioned"
    monkeypatch.setattr(provisioning_session, "PROVISIONED_MARKER_PATH", str(marker_path))

    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()
    monkeypatch.setattr(session._nm, "connect_to_network", lambda *a, **k: False)

    _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "wrongpass"})
    _wait_for_state(session, {State.FAILED})

    assert session.state == State.FAILED
    assert not marker_path.exists()


def test_marker_write_failure_is_logged_not_raised(monkeypatch, caplog):
    """A device that genuinely joined the real network must not be
    reported as failed just because this bookkeeping write could not
    happen (missing directory, read-only filesystem, permissions)."""
    # A path with a parent that cannot exist (nested under a file, not a
    # directory) reliably fails os.makedirs/open the same way a
    # permissions problem would, without needing an actual read-only
    # mount in the test environment.
    monkeypatch.setattr(
        provisioning_session, "PROVISIONED_MARKER_PATH", "/dev/null/not-a-real-directory/provisioned"
    )

    session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = session.start()

    with caplog.at_level("WARNING", logger="teton.session"):
        _configurator_send(session, pairing.pubkey_b64, {"ssid": "Bunkeren", "password": "rightpass"})
        _wait_for_state(session, {State.CONNECTED, State.FAILED})

    assert session.state == State.CONNECTED
    assert "Could not write provisioned marker" in caplog.text


# -- factory_reset(): the in-process equivalent of scripts/factory_reset.sh,
# called by device/button_listener.py's 6s+-hold action


def test_factory_reset_removes_an_existing_provisioned_marker(tmp_path, monkeypatch):
    marker_path = tmp_path / "provisioned"
    marker_path.write_text("teton-deadbeef\n")
    monkeypatch.setattr(provisioning_session, "PROVISIONED_MARKER_PATH", str(marker_path))

    session = ProvisioningSession(interface="wlan0", simulate=True)
    session.factory_reset()

    assert not marker_path.exists()


def test_factory_reset_with_no_marker_present_does_not_raise(tmp_path, monkeypatch):
    marker_path = tmp_path / "provisioned"
    monkeypatch.setattr(provisioning_session, "PROVISIONED_MARKER_PATH", str(marker_path))
    assert not marker_path.exists()

    session = ProvisioningSession(interface="wlan0", simulate=True)
    session.factory_reset()  # must not raise


def test_factory_reset_deletes_both_saved_connection_profiles(tmp_path, monkeypatch):
    monkeypatch.setattr(provisioning_session, "PROVISIONED_MARKER_PATH", str(tmp_path / "provisioned"))
    session = ProvisioningSession(interface="wlan0", simulate=True)
    deleted = []
    monkeypatch.setattr(session._nm, "delete_connection", lambda name: deleted.append(name))

    session.factory_reset()

    assert deleted == [provisioning_session.TARGET_CONNECTION_NAME, provisioning_session.AP_CONNECTION_NAME]


def test_factory_reset_marker_removal_failure_is_logged_not_raised(tmp_path, monkeypatch, caplog):
    marker_path = tmp_path / "provisioned"
    marker_path.write_text("teton-deadbeef\n")
    monkeypatch.setattr(provisioning_session, "PROVISIONED_MARKER_PATH", str(marker_path))

    session = ProvisioningSession(interface="wlan0", simulate=True)
    with monkeypatch.context() as m:
        m.setattr(provisioning_session.os, "remove", lambda *a, **k: (_ for _ in ()).throw(OSError("Permission denied")))
        with caplog.at_level("WARNING", logger="teton.session"):
            session.factory_reset()  # must not raise
    assert "could not remove provisioned marker" in caplog.text


# -- close_ap(): tears the setup AP down when nobody ever submits
# credentials before its open window runs out (app.py's
# _exit_after_ap_window_expires, feature/button-instead-of-pin
# branch), as opposed to factory_reset() above, which additionally
# clears the provisioned marker and is used for a device that already
# has (or had) real credentials.


def test_close_ap_stops_the_access_point(monkeypatch):
    session = ProvisioningSession(interface="wlan0", simulate=True)
    calls = []
    monkeypatch.setattr(session._nm, "stop_access_point", lambda: calls.append("stop"))

    session.close_ap()

    assert calls == ["stop"]


def test_close_ap_disables_captive_dns_and_the_single_client_limit(monkeypatch):
    session = ProvisioningSession(interface="wlan0", simulate=True)
    calls = []
    monkeypatch.setattr(session._nm, "disable_captive_dns", lambda: calls.append("disable_dns"))
    monkeypatch.setattr(
        session._nm, "remove_single_client_limit", lambda interface: calls.append(f"remove_limit:{interface}")
    )

    session.close_ap()

    assert calls == ["disable_dns", "remove_limit:wlan0"]


def test_close_ap_resets_state_to_idle():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    session.start()
    assert session.state == State.WAITING_FOR_CREDENTIALS

    session.close_ap()

    assert session.state == State.IDLE


def test_close_ap_does_not_raise_if_the_ap_was_never_started():
    session = ProvisioningSession(interface="wlan0", simulate=True)

    session.close_ap()  # must not raise, same best-effort nmcli calls factory_reset() relies on
