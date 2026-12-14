import os
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

from network_manager import ApConfig, NetworkManager


def _completed(stdout="", returncode=0, stderr=""):
    return MagicMock(stdout=stdout, stderr=stderr, returncode=returncode)


class _FakeClock:
    """Deterministic stand-in for time.time()/time.sleep() so a timeout
    loop can be exercised without the test actually waiting."""

    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


# -- _wait_for_ssid: the actual fix, replacing the old fixed-count retry ----


def test_wait_for_ssid_returns_true_once_the_network_shows_up():
    """Right after the AP comes down, nmcli's scan list is stale. The first
    scan can legitimately come back without the target network; this must
    keep polling rather than giving up on the first empty list."""
    nm = NetworkManager(simulate=False)
    responses = [
        _completed(),  # initial rescan request
        _completed(stdout=""),  # first "wifi list": not there yet
        _completed(),  # second rescan request
        _completed(stdout="Bunkeren\nSomeOtherNetwork\n"),  # now it is
    ]
    with patch("network_manager.subprocess.run", side_effect=responses), patch(
        "network_manager.time.sleep"
    ):
        found = nm._wait_for_ssid("wlo1", "Bunkeren", scan_timeout_s=5, poll_interval_s=0.01)
    assert found is True


def test_wait_for_ssid_gives_up_after_the_timeout():
    nm = NetworkManager(simulate=False)
    clock = _FakeClock()
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(stdout="SomeOtherNetwork\n"),
    ), patch("network_manager.time.time", clock.time), patch(
        "network_manager.time.sleep", clock.sleep
    ):
        found = nm._wait_for_ssid("wlo1", "Bunkeren", scan_timeout_s=5, poll_interval_s=1)
    assert found is False


# -- connect_to_network: must not attempt to join before the scan sees it --


def test_connect_to_network_waits_for_the_scan_before_joining(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    responses = [
        _completed(),  # connection delete (stale profile cleanup)
        _completed(),  # rescan, inside _wait_for_ssid
        _completed(stdout="Bunkeren\n"),  # wifi list, found immediately
        _completed(),  # connection load <path>
        _completed(stdout="secret\n"),  # secret-loaded check, sees it immediately
        _completed(returncode=0),  # connection up
        _completed(stdout="activated\n"),  # _wait_for_active poll
    ]
    with patch("network_manager.subprocess.run", side_effect=responses), patch(
        "network_manager.time.sleep"
    ):
        result = nm.connect_to_network("wlo1", "Bunkeren", "secret", timeout_s=5, scan_timeout_s=5)
    assert result is True


def test_connect_to_network_never_attempts_to_join_if_ssid_never_appears():
    """This is the regression this fix targets: failing fast and cleanly,
    without ever bringing the target connection up against a network
    nmcli cannot yet see, instead of a blind join attempt that nmcli
    always rejects with "no network with SSID found" in that state."""
    nm = NetworkManager(simulate=False)
    clock = _FakeClock()
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        return _completed(stdout="SomeOtherNetwork\n")

    with patch("network_manager.subprocess.run", side_effect=fake_run), patch(
        "network_manager.time.time", clock.time
    ), patch("network_manager.time.sleep", clock.sleep):
        result = nm.connect_to_network("wlo1", "Bunkeren", "secret", scan_timeout_s=3)

    assert result is False
    assert not any(call[:2] == ["connection", "up"] for call in calls)


def test_connect_to_network_loads_the_written_profile_file_directly(tmp_path, monkeypatch):
    """Switched from a blanket "connection reload" (rescans every system
    connection NM knows about) to "connection load <path>", targeted at
    the exact file just written. This is nmcli's documented way to pick
    up one new or changed keyfile, and was the other half (with
    psk-flags=0) of the attempted fix for nmcli occasionally reporting
    this connection's secret as missing right after a delete+rewrite.
    See TARGET_SECRET_MISSING_MARKER and docs/DEVELOPMENT_LOG.md."""
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    calls = []

    def record(args, **kwargs):
        calls.append(list(args))
        return _completed(stdout="Bunkeren\nactivated\n")

    with patch("network_manager.subprocess.run", side_effect=record), patch(
        "network_manager.time.sleep"
    ):
        result = nm.connect_to_network("wlo1", "Bunkeren", "secret", timeout_s=5, scan_timeout_s=5)

    assert result is True
    expected_path = str(tmp_path / f"{network_manager.TARGET_CONNECTION_NAME}.nmconnection")
    assert ["nmcli", "connection", "load", expected_path] in calls
    assert not any(call == ["nmcli", "connection", "reload"] for call in calls)


def test_connect_to_network_simulate_mode_never_shells_out(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=True)
    with patch("network_manager.subprocess.run") as run_mock:
        result = nm.connect_to_network("wlan0", "AnySSID", "pw")
    assert result is True
    run_mock.assert_not_called()
    assert list(tmp_path.iterdir()) == []  # simulate mode must not touch disk either


# -- _wait_for_secret_loaded: the fix for the real-hardware "secrets were
# required, but not provided" failure (see docs/DEVELOPMENT_LOG.md) --


def test_wait_for_secret_loaded_returns_true_once_nmcli_reports_it():
    """Right after "connection reload", nmcli can briefly still report no
    secret for the connection just written to disk. The first check can
    legitimately come back empty; this must keep polling rather than
    giving up on the first empty result."""
    nm = NetworkManager(simulate=False)
    responses = [
        _completed(stdout=""),  # not loaded yet
        _completed(stdout="thepassword\n"),  # now it is
    ]
    with patch("network_manager.subprocess.run", side_effect=responses), patch(
        "network_manager.time.sleep"
    ):
        found = nm._wait_for_secret_loaded(timeout_s=5, poll_interval_s=0.01)
    assert found is True


def test_wait_for_secret_loaded_gives_up_after_the_timeout():
    nm = NetworkManager(simulate=False)
    clock = _FakeClock()
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(stdout=""),
    ), patch("network_manager.time.time", clock.time), patch(
        "network_manager.time.sleep", clock.sleep
    ):
        found = nm._wait_for_secret_loaded(timeout_s=3, poll_interval_s=1)
    assert found is False


# -- connect_to_network: retrying the real "secrets were required, but not
# provided" failure seen once on real hardware (see docs/DEVELOPMENT_LOG.md) --


def test_connect_to_network_retries_once_when_nmcli_reports_the_secret_missing(tmp_path, monkeypatch):
    """Seen once on real hardware: "connection up" failing right after a
    keyfile write and reload, with nmcli reporting the wifi-security
    secret as missing even though the keyfile on disk already has it.
    A retry of the whole write/reload/up sequence must recover without
    the caller ever seeing a failure, matching what happened when a
    human retried manually through the captive portal."""
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    secret_missing = _completed(
        returncode=1,
        stderr=(
            "Warning: password for '802-11-wireless-security.psk' not given "
            "in 'passwd-file' and nmcli cannot ask without '--ask' option.\n"
            "Error: Connection activation failed: Secrets were required, but "
            "not provided."
        ),
    )
    responses = [
        _completed(),  # connection delete (initial cleanup)
        _completed(),  # rescan, inside _wait_for_ssid
        _completed(stdout="Bunkeren\n"),  # wifi list, found immediately
        _completed(),  # connection load <path> (attempt 1)
        _completed(stdout="secret\n"),  # secret-loaded check (attempt 1)
        secret_missing,  # connection up fails (attempt 1)
        _completed(),  # connection delete (cleanup before retry)
        _completed(),  # connection load <path> (attempt 2)
        _completed(stdout="secret\n"),  # secret-loaded check (attempt 2)
        _completed(returncode=0),  # connection up succeeds (attempt 2)
        _completed(stdout="activated\n"),  # _wait_for_active poll
    ]
    with patch("network_manager.subprocess.run", side_effect=responses) as run_mock, patch(
        "network_manager.time.sleep"
    ) as sleep_mock:
        result = nm.connect_to_network("wlo1", "Bunkeren", "secret", timeout_s=5, scan_timeout_s=5)

    assert result is True
    up_calls = [c.args[0] for c in run_mock.call_args_list if c.args[0][1:3] == ["connection", "up"]]
    assert len(up_calls) == 2
    # The retry now waits TARGET_RETRY_BACKOFF_S before its second attempt
    # (see network_manager.TARGET_RETRY_BACKOFF_S), confirmed real on real
    # hardware a second time: an immediate retry alone was not enough.
    assert network_manager.TARGET_RETRY_BACKOFF_S in [c.args[0] for c in sleep_mock.call_args_list]


def test_connect_to_network_gives_up_after_the_retry_also_fails_with_secret_missing(tmp_path, monkeypatch):
    """The retry is bounded at one: if nmcli reports the same failure
    again right after a second write/reload, this must give up and
    report failure rather than retrying forever. The responses list
    below has exactly as many entries as two attempts need, so a third
    attempt would raise StopIteration and fail this test on its own."""
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    secret_missing = _completed(
        returncode=1,
        stderr="Error: Connection activation failed: Secrets were required, but not provided.",
    )
    responses = [
        _completed(),  # connection delete (initial cleanup)
        _completed(),  # rescan
        _completed(stdout="Bunkeren\n"),  # wifi list
        _completed(),  # connection load <path> (attempt 1)
        _completed(stdout="secret\n"),  # secret check (attempt 1)
        secret_missing,  # connection up fails (attempt 1)
        _completed(),  # connection delete (cleanup before retry)
        _completed(),  # connection load <path> (attempt 2)
        _completed(stdout="secret\n"),  # secret check (attempt 2)
        secret_missing,  # connection up fails again (attempt 2)
    ]
    with patch("network_manager.subprocess.run", side_effect=responses) as run_mock, patch(
        "network_manager.time.sleep"
    ):
        result = nm.connect_to_network("wlo1", "Bunkeren", "secret", timeout_s=5, scan_timeout_s=5)

    assert result is False
    up_calls = [c.args[0] for c in run_mock.call_args_list if c.args[0][1:3] == ["connection", "up"]]
    assert len(up_calls) == 2


def test_connect_to_network_does_not_retry_on_an_unrelated_nmcli_error(tmp_path, monkeypatch):
    """Only the specific "secret missing" failure gets a retry. Any other
    nmcli failure (the AP actually rejecting the password, the device
    disappearing, etc.) must fail immediately, since a retry can never
    fix it. The responses list has exactly one entry for "connection
    up", so a retry attempt would raise StopIteration and fail this
    test on its own."""
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    responses = [
        _completed(),  # connection delete
        _completed(),  # rescan
        _completed(stdout="Bunkeren\n"),  # wifi list
        _completed(),  # connection load <path>
        _completed(stdout="secret\n"),  # secret check
        _completed(returncode=1, stderr="Error: some unrelated nmcli failure"),  # connection up fails
    ]
    with patch("network_manager.subprocess.run", side_effect=responses) as run_mock, patch(
        "network_manager.time.sleep"
    ):
        result = nm.connect_to_network("wlo1", "Bunkeren", "secret", timeout_s=5, scan_timeout_s=5)

    assert result is False
    up_calls = [c.args[0] for c in run_mock.call_args_list if c.args[0][1:3] == ["connection", "up"]]
    assert len(up_calls) == 1


# -- the actual fix: the real facility password must never be an nmcli argument --


def test_connect_to_network_never_puts_the_real_password_on_the_command_line(tmp_path, monkeypatch):
    """Previously this called "nmcli device wifi connect <ssid> password
    <password> ...", putting the real facility password in this
    process's own argv, briefly visible via /proc/<pid>/cmdline to
    anything able to read it while nmcli ran. The password must now
    reach NetworkManager only through a 0600 keyfile on disk, never as
    a command argument."""
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    secret_password = "CorrectHorseBatteryStaple123"
    calls = []

    def record(args, **kwargs):
        calls.append(list(args))
        return _completed(stdout="Bunkeren\nactivated\n")

    with patch("network_manager.subprocess.run", side_effect=record), patch(
        "network_manager.time.sleep"
    ):
        result = nm.connect_to_network("wlo1", "Bunkeren", secret_password, timeout_s=5, scan_timeout_s=5)

    assert result is True
    assert not any(secret_password in arg for call in calls for arg in call)
    profile = tmp_path / f"{network_manager.TARGET_CONNECTION_NAME}.nmconnection"
    assert secret_password in profile.read_text()


def test_write_target_connection_profile_sets_0600_permissions(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    path = nm._write_target_connection_profile("wlo1", "Bunkeren", "hunter2")

    mode = os.stat(path).st_mode & 0o777
    assert mode == 0o600


def test_write_target_connection_profile_contains_ssid_interface_and_password(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    path = nm._write_target_connection_profile("wlo1", "Bunkeren", "hunter2")

    with open(path, encoding="utf-8") as f:
        contents = f.read()
    assert f"id={network_manager.TARGET_CONNECTION_NAME}" in contents
    assert "interface-name=wlo1" in contents
    assert "ssid=Bunkeren" in contents
    assert "psk=hunter2" in contents
    assert "psk-flags=0" in contents


def test_write_target_connection_profile_never_touches_disk_in_simulate_mode(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=True)
    nm._write_target_connection_profile("wlo1", "Bunkeren", "hunter2")
    assert list(tmp_path.iterdir()) == []


# -- keyfile-injection guard: _write_target_connection_profile writes
# ssid/password straight into an INI-style file with no escaping, so a
# literal newline in either one must be refused outright rather than
# silently split into new keyfile lines. provisioning_session.py already
# rejects this before calling in here; these tests cover the second,
# independent guard at the point the file is actually written, in case a
# future caller reaches this code without going through that
# validation. ------------------------------------------------------------


def test_write_target_connection_profile_rejects_a_password_with_a_newline(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)

    with pytest.raises(ValueError, match="control character"):
        nm._write_target_connection_profile("wlo1", "Bunkeren", "hunter2\nkey-mgmt=none")
    # Must refuse before writing anything, not write a corrupted file.
    assert list(tmp_path.iterdir()) == []


def test_write_target_connection_profile_rejects_an_ssid_with_a_newline(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)

    with pytest.raises(ValueError, match="control character"):
        nm._write_target_connection_profile("wlo1", "Bunkeren\n[connection]\nid=evil", "hunter2")
    assert list(tmp_path.iterdir()) == []


def test_write_target_connection_profile_rejects_control_characters_even_in_simulate_mode(tmp_path, monkeypatch):
    """The check runs before the simulate short-circuit, so a direct
    caller gets the same refusal in tests as on real hardware, rather
    than simulate mode silently waving through a value that would have
    corrupted a real keyfile."""
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=True)

    with pytest.raises(ValueError, match="control character"):
        nm._write_target_connection_profile("wlo1", "Bunkeren", "hunter2\nkey-mgmt=none")


def test_connect_to_network_fails_cleanly_instead_of_raising_on_a_malicious_password(tmp_path, monkeypatch):
    """A caller that bypasses provisioning_session's own validation and
    reaches connect_to_network directly with a value that would corrupt
    the keyfile must get an ordinary False back, through the same
    recovery path as a wrong password, not an unhandled exception out of
    a function every existing caller treats as returning bool."""
    import network_manager

    monkeypatch.setattr(network_manager, "NM_SYSTEM_CONNECTIONS_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    calls = []

    def record(args, **kwargs):
        calls.append(list(args))
        if "list" in args:
            return _completed(stdout="Bunkeren\n")
        return _completed()

    with patch("network_manager.subprocess.run", side_effect=record), patch(
        "network_manager.time.sleep"
    ):
        result = nm.connect_to_network("wlo1", "Bunkeren", "hunter2\nkey-mgmt=none", timeout_s=5, scan_timeout_s=5)

    assert result is False
    # Rejected right after the scan succeeds, before ever writing the
    # keyfile or calling "connection load"/"connection up".
    assert not any(call[:2] == ["connection", "load"] for call in calls)
    assert not any(call[:2] == ["connection", "up"] for call in calls)
    assert list(tmp_path.iterdir()) == []


# -- logging must never contain the real Wi-Fi password ---------------------


def test_real_password_never_appears_in_a_log_line(caplog):
    """_run() used to log its full nmcli argument list at DEBUG, which
    includes the real target-network password as a plain positional
    argument. If DEBUG logging is ever turned on in production, that
    password would land in the application log verbatim."""
    nm = NetworkManager(simulate=True)  # simulate mode also logs the args, at INFO
    secret_password = "CorrectHorseBatteryStaple123"
    with caplog.at_level("DEBUG", logger="teton.network_manager"):
        nm._run(["device", "wifi", "connect", "Bunkeren", "password", secret_password, "ifname", "wlo1"])

    assert secret_password not in caplog.text
    assert "***" in caplog.text


# -- best_effort cleanup calls must not log as scary, unexplained errors ----
#
# start_access_point(), stop_access_point(), and connect_to_network() each
# begin by deleting a same-named connection profile that may not exist yet
# (first run, or any run after a clean teardown). nmcli correctly reports
# that as a failure, but the caller never treats it as one, so logging it
# unconditionally at ERROR made every normal run print a line that looked
# like something was broken when nothing was.


def test_run_logs_best_effort_failures_at_debug_not_error(caplog):
    nm = NetworkManager(simulate=False)
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(returncode=1, stderr="Error: unknown connection 'x'."),
    ):
        with caplog.at_level("DEBUG", logger="teton.network_manager"):
            nm._run(["connection", "delete", "x"], best_effort=True)

    assert "unknown connection" in caplog.text
    assert not any(r.levelname == "ERROR" for r in caplog.records)


def test_run_still_logs_non_best_effort_failures_at_error(caplog):
    """Regression check: a real failure the caller does act on (e.g. the
    hotspot command itself) must keep showing up at ERROR, unaffected by
    the best_effort path added for the cleanup calls."""
    nm = NetworkManager(simulate=False)
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(returncode=1, stderr="Error: some real failure."),
    ):
        with caplog.at_level("DEBUG", logger="teton.network_manager"):
            nm._run(["device", "wifi", "hotspot"])

    assert any(r.levelname == "ERROR" for r in caplog.records)


# -- _run must bound every nmcli call, not just the polling loops built --
#
# Caught on real hardware: connect_to_network()'s own timeout_s and
# scan_timeout_s only ever bounded the polling loops around nmcli, never
# the "connection up" subprocess call itself. subprocess.run had no
# timeout at all, so a single hung nmcli call (real-world nmcli is known
# to do this against a slow or unresponsive AP) left the whole join stuck
# forever with no error, no retry, and no way to recover short of killing
# the process. See NMCLI_CALL_TIMEOUT_S's own comment in network_manager.py.


def test_run_treats_a_timed_out_nmcli_call_as_an_ordinary_failure(caplog):
    """A hang must come back as a normal failed CompletedProcess (non-zero
    returncode, a stderr message), the same shape every existing caller
    already branches on, not a raised exception every caller would need
    its own handling for."""
    nm = NetworkManager(simulate=False)
    with patch(
        "network_manager.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd=["nmcli", "connection", "up"], timeout=30.0),
    ):
        with caplog.at_level("ERROR", logger="teton.network_manager"):
            result = nm._run(["connection", "up", "teton-target-network"])

    assert result.returncode != 0
    assert "timed out" in result.stderr
    assert "timed out" in caplog.text


def test_run_passes_a_timeout_to_the_real_subprocess_call():
    """The bound has to actually reach subprocess.run: a timeout_s
    parameter that nothing ever passes through would be no bound at all."""
    nm = NetworkManager(simulate=False)
    with patch("network_manager.subprocess.run", return_value=_completed()) as run_mock:
        nm._run(["connection", "show"])

    assert run_mock.call_args.kwargs.get("timeout") == pytest.approx(30.0)


def test_run_honors_a_caller_supplied_timeout():
    nm = NetworkManager(simulate=False)
    with patch("network_manager.subprocess.run", return_value=_completed()) as run_mock:
        nm._run(["connection", "show"], timeout_s=5.0)

    assert run_mock.call_args.kwargs.get("timeout") == pytest.approx(5.0)


def test_run_best_effort_timeout_is_still_logged_as_a_real_error(caplog):
    """A timeout on a best-effort cleanup call (e.g. deleting a profile
    that may not exist) is still a real, unexpected failure worth an
    ERROR, unlike an ordinary "unknown connection" result: nmcli hanging
    is never an expected outcome of "there was nothing to clean up"."""
    nm = NetworkManager(simulate=False)
    with patch(
        "network_manager.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd=["nmcli", "connection", "delete", "x"], timeout=30.0),
    ):
        with caplog.at_level("DEBUG", logger="teton.network_manager"):
            nm._run(["connection", "delete", "x"], best_effort=True)

    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_start_access_point_does_not_log_an_error_on_the_first_ever_run(caplog):
    """End-to-end version of the above: a fresh device with no stale
    teton-provisioning-ap profile to delete must start its AP without
    printing anything at ERROR, even though nmcli's own delete call
    fails."""
    nm = NetworkManager(simulate=False)
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[:2] == ["connection", "delete"]:
            return _completed(returncode=1, stderr="Error: unknown connection.")
        if args[1:6] == ["-t", "-f", "GENERAL.STATE", "device", "show"]:
            return _completed(stdout="30 (disconnected)\n")
        return _completed(returncode=0)

    with patch("network_manager.subprocess.run", side_effect=fake_run):
        with caplog.at_level("DEBUG", logger="teton.network_manager"):
            nm.start_access_point(ApConfig(interface="wlo1", ssid="Teton-Setup-x", passphrase="pw"))

    assert not any(r.levelname == "ERROR" for r in caplog.records)


# -- start_access_point must not require the interface to already be idle --
#
# nmcli device wifi hotspot documents disconnecting an already-connected
# interface itself, but this was observed on real hardware to fail with
# "IP configuration could not be reserved (no available address, timeout,
# etc.)" when the interface was still actively holding a lease. A test
# laptop doubling as the device, with its own normal Wi-Fi connection up
# for SSH/internet, hits this; so would a device recovering from an
# earlier run that never cleanly tore down. Disconnecting explicitly
# first, before ever touching the AP connection profile, puts either
# case into the same clean state a freshly-flashed device would already
# be in.


def test_start_access_point_disconnects_the_interface_before_anything_else():
    nm = NetworkManager(simulate=False)
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[1:6] == ["-t", "-f", "GENERAL.STATE", "device", "show"]:
            return _completed(stdout="30 (disconnected)\n")
        return _completed()

    with patch("network_manager.subprocess.run", side_effect=fake_run):
        nm.start_access_point(ApConfig(interface="wlo1", ssid="Teton-Setup-x", passphrase="pw"))

    assert calls[0] == ["nmcli", "device", "disconnect", "wlo1"]


def test_start_access_point_still_starts_if_the_interface_was_already_idle(caplog):
    """The common production case: a freshly-flashed device was never
    connected to anything, so nmcli's disconnect call fails with "not
    active". That must not block the AP from starting, and must not log
    as an error, the same best_effort contract as the stale-profile
    cleanup below it."""
    nm = NetworkManager(simulate=False)

    def fake_run(args, **kwargs):
        if args[:2] == ["device", "disconnect"]:
            return _completed(returncode=1, stderr="Error: Device 'wlo1' is not active.")
        if args[1:6] == ["-t", "-f", "GENERAL.STATE", "device", "show"]:
            return _completed(stdout="30 (disconnected)\n")
        return _completed(returncode=0)

    with patch("network_manager.subprocess.run", side_effect=fake_run):
        with caplog.at_level("DEBUG", logger="teton.network_manager"):
            nm.start_access_point(ApConfig(interface="wlo1", ssid="Teton-Setup-x", passphrase="pw"))

    assert not any(r.levelname == "ERROR" for r in caplog.records)


# -- the actual fix for "Connection activation failed: The device's active
# connection disappeared.", observed on real hardware right after the
# disconnect added above: the hotspot activation must not fire until the
# device has actually settled into disconnected, not just immediately
# after the disconnect command returns.


def test_wait_for_device_disconnected_returns_true_once_settled():
    nm = NetworkManager(simulate=False)
    responses = [
        _completed(stdout="100 (connected)\n"),  # still settling
        _completed(stdout="30 (disconnected)\n"),  # now idle
    ]
    with patch("network_manager.subprocess.run", side_effect=responses), patch(
        "network_manager.time.sleep"
    ):
        found = nm._wait_for_device_disconnected("wlo1", timeout_s=5, poll_interval_s=0.01)
    assert found is True


def test_wait_for_device_disconnected_gives_up_after_the_timeout():
    nm = NetworkManager(simulate=False)
    clock = _FakeClock()
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(stdout="100 (connecting)\n"),
    ), patch("network_manager.time.time", clock.time), patch(
        "network_manager.time.sleep", clock.sleep
    ):
        found = nm._wait_for_device_disconnected("wlo1", timeout_s=5, poll_interval_s=1)
    assert found is False


def test_start_access_point_waits_for_the_interface_to_settle_before_the_hotspot_call():
    """Integration-level version of the fix: the hotspot command must not
    be issued while the device is still mid-transition from the
    disconnect, which is exactly the race that produced "The device's
    active connection disappeared" on real hardware."""
    nm = NetworkManager(simulate=False)
    calls = []
    state_responses = iter(["100 (connecting)\n", "100 (connecting)\n", "30 (disconnected)\n"])

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[1:6] == ["-t", "-f", "GENERAL.STATE", "device", "show"]:
            return _completed(stdout=next(state_responses))
        return _completed()

    with patch("network_manager.subprocess.run", side_effect=fake_run), patch(
        "network_manager.time.sleep"
    ):
        nm.start_access_point(ApConfig(interface="wlo1", ssid="Teton-Setup-x", passphrase="pw"))

    hotspot_index = next(i for i, c in enumerate(calls) if c[1:4] == ["device", "wifi", "hotspot"])
    state_check_indices = [i for i, c in enumerate(calls) if c[1:4] == ["-t", "-f", "GENERAL.STATE"]]
    assert len(state_check_indices) == 3
    assert all(i < hotspot_index for i in state_check_indices)


def test_redact_for_log_only_touches_the_value_after_password():
    from network_manager import _redact_for_log

    args = ["device", "wifi", "connect", "Bunkeren", "password", "hunter2", "ifname", "wlo1"]
    redacted = _redact_for_log(args)

    assert redacted == ["device", "wifi", "connect", "Bunkeren", "password", "***", "ifname", "wlo1"]
    # Original list is untouched; the real call still needs the real value.
    assert args[5] == "hunter2"


# -- captive-portal DNS hijack: wildcard every lookup on the AP to the device
#
# enable_captive_dns used to always reload dnsmasq via a SIGHUP. That was
# measured against a real Ubuntu 26.04 LTS laptop and found to do nothing
# at all: a freshly spawned dnsmasq picked up the hijack file immediately,
# a SIGHUP to an already-running one did not. The fix bounces the AP
# connection instead (_restart_dnsmasq), and prestage_captive_dns writes
# the file before the AP exists at all so the common case, where
# NetworkManager's shared mode picks its usual default gateway, never
# needs a restart in the first place.


def test_prestage_captive_dns_writes_the_default_guess_without_restarting(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    with patch.object(nm, "_restart_dnsmasq") as restart_mock:
        nm.prestage_captive_dns()

    conf = tmp_path / network_manager.DNSMASQ_HIJACK_FILE
    assert conf.read_text() == f"address=/#/{network_manager.DEFAULT_SHARED_AP_GATEWAY}\n"
    restart_mock.assert_not_called()  # nothing is running yet to restart


def test_prestage_captive_dns_logs_what_it_wrote(tmp_path, monkeypatch, caplog):
    """Debug-level, not info: this fires on every AP start, including
    retries, so it must not be as loud as enable_captive_dns's own
    confirmation, but it still needs to be findable when debugging."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    with caplog.at_level("DEBUG", logger="teton.network_manager"):
        nm.prestage_captive_dns("10.42.0.1")

    assert "10.42.0.1" in caplog.text


def test_enable_captive_dns_skips_restart_when_the_prestaged_guess_already_matches(tmp_path, monkeypatch):
    """The common case this whole change is for: NetworkManager picked
    the same gateway IP prestage_captive_dns already guessed, so the
    dnsmasq that just spawned already has the right file and bouncing
    the connection again would be pure, disruptive waste."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    with patch.object(nm, "_restart_dnsmasq") as restart_mock:
        nm.prestage_captive_dns("10.42.0.1")
        nm.enable_captive_dns("10.42.0.1")

    conf = tmp_path / network_manager.DNSMASQ_HIJACK_FILE
    assert conf.read_text() == "address=/#/10.42.0.1\n"
    restart_mock.assert_not_called()


def test_enable_captive_dns_restarts_when_the_real_ip_differs_from_the_guess(tmp_path, monkeypatch):
    """The fallback case: NetworkManager picked a gateway other than the
    guessed default. The file must end up with the real address, and the
    restart must happen since the already-running dnsmasq has the wrong
    one loaded."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    with patch.object(nm, "_restart_dnsmasq") as restart_mock:
        nm.prestage_captive_dns("10.42.0.1")
        nm.enable_captive_dns("10.42.1.77")

    conf = tmp_path / network_manager.DNSMASQ_HIJACK_FILE
    assert conf.read_text() == "address=/#/10.42.1.77\n"
    restart_mock.assert_called_once()


def test_enable_captive_dns_restarts_when_nothing_was_prestaged(tmp_path, monkeypatch):
    """No prestage_captive_dns call at all (e.g. a caller that skips it)
    must still work correctly, just always paying for the restart since
    there is no existing file to compare against."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    with patch.object(nm, "_restart_dnsmasq") as restart_mock:
        nm.enable_captive_dns("10.42.0.1")

    conf = tmp_path / network_manager.DNSMASQ_HIJACK_FILE
    assert conf.read_text() == "address=/#/10.42.0.1\n"
    restart_mock.assert_called_once()


def test_restart_dnsmasq_bounces_the_ap_connection():
    """The actual fix: down then up, through nmcli, not a signal."""
    nm = NetworkManager(simulate=False)
    calls = []
    with patch(
        "network_manager.subprocess.run",
        side_effect=lambda args, **kw: calls.append(list(args)) or _completed(),
    ):
        nm._restart_dnsmasq()
    assert calls == [
        ["nmcli", "connection", "down", "teton-provisioning-ap"],
        ["nmcli", "connection", "up", "teton-provisioning-ap"],
    ]


def test_disable_captive_dns_removes_the_file_without_restarting(tmp_path, monkeypatch):
    """disable_captive_dns runs after stop_access_point() has already
    deleted the AP connection and its dnsmasq with it, so there is
    nothing left to restart here, only the stale file to clean up."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    with patch.object(nm, "_restart_dnsmasq"):
        nm.enable_captive_dns("10.42.0.1")
    conf = tmp_path / network_manager.DNSMASQ_HIJACK_FILE
    assert conf.exists()

    with patch.object(nm, "_restart_dnsmasq") as restart_mock:
        nm.disable_captive_dns()
    assert not conf.exists()
    restart_mock.assert_not_called()


def test_disable_captive_dns_is_a_no_op_if_nothing_to_remove(tmp_path, monkeypatch):
    """Must not raise just because the AP was never hijacked in the first
    place (e.g. enable_captive_dns itself failed earlier)."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    with patch.object(nm, "_restart_dnsmasq") as restart_mock:
        nm.disable_captive_dns()
    restart_mock.assert_not_called()


def test_captive_dns_is_simulated_and_never_touches_disk_in_simulate_mode(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=True)
    nm.prestage_captive_dns()
    nm.enable_captive_dns("10.42.0.1")
    nm.disable_captive_dns()
    assert list(tmp_path.iterdir()) == []


def test_enable_captive_dns_failure_is_logged_not_raised(tmp_path, monkeypatch, caplog):
    """A read-only or missing parent directory (no root, different distro
    layout) must degrade to a warning, never crash the provisioning flow."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path / "does" / "not" / "exist"))
    nm = NetworkManager(simulate=False)
    with patch("network_manager.os.makedirs", side_effect=OSError("Permission denied")):
        with caplog.at_level("WARNING", logger="teton.network_manager"):
            nm.enable_captive_dns("10.42.0.1")  # must not raise
    assert "Could not enable captive-portal DNS hijack" in caplog.text


def test_prestage_captive_dns_failure_is_logged_not_raised(tmp_path, monkeypatch, caplog):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path / "does" / "not" / "exist"))
    nm = NetworkManager(simulate=False)
    with patch("network_manager.os.makedirs", side_effect=OSError("Permission denied")):
        with caplog.at_level("WARNING", logger="teton.network_manager"):
            nm.prestage_captive_dns()  # must not raise
    assert "Could not pre-stage captive-portal DNS hijack" in caplog.text


# -- single-client limit: at most one device may hold a lease on the AP -----
#
# A physical-button confirmation (see docs/ARCHITECTURE.md's headless-device
# section) cannot by itself say which of several connected phones it is
# meant to approve. This closes that ambiguity one layer down, at the DHCP
# server, so there is never more than one candidate connected in the first
# place. It reuses the same conf-dir mechanism as the captive-DNS hijack,
# including the same "must be written before the AP's dnsmasq first spawns"
# constraint, since this file is also only read at dnsmasq startup.


def test_limit_ap_to_single_client_writes_the_lease_cap(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    nm.limit_ap_to_single_client()

    conf = tmp_path / network_manager.DHCP_SINGLE_CLIENT_FILE
    assert conf.read_text() == "dhcp-lease-max=1\n"


def test_limit_ap_to_single_client_logs_at_info_so_it_is_visible_by_default(tmp_path, monkeypatch, caplog):
    """Info, not debug: unlike the DNS hijack's own internal bookkeeping,
    this is a security-relevant setting worth confirming by default when
    testing on real hardware, without needing debug logging turned on."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    with caplog.at_level("INFO", logger="teton.network_manager"):
        nm.limit_ap_to_single_client()

    assert any(r.levelname == "INFO" and "single" in r.message.lower() for r in caplog.records)


def test_limit_ap_to_single_client_is_unconditional_unlike_the_dns_hijack(tmp_path, monkeypatch):
    """Unlike enable_captive_dns, this value never depends on anything
    discovered at runtime, so repeated calls always just (re)write the
    same fixed content rather than comparing against what is already
    there."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    nm.limit_ap_to_single_client()
    nm.limit_ap_to_single_client()

    conf = tmp_path / network_manager.DHCP_SINGLE_CLIENT_FILE
    assert conf.read_text() == "dhcp-lease-max=1\n"


def test_remove_single_client_limit_removes_the_file(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    monkeypatch.setattr(network_manager, "NM_DNSMASQ_LEASE_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    nm.limit_ap_to_single_client()
    conf = tmp_path / network_manager.DHCP_SINGLE_CLIENT_FILE
    assert conf.exists()

    nm.remove_single_client_limit("wlo1")
    assert not conf.exists()


def test_remove_single_client_limit_is_a_no_op_if_nothing_to_remove(tmp_path, monkeypatch):
    """Must not raise just because the AP was never limited in the first
    place (e.g. limit_ap_to_single_client itself failed earlier)."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    monkeypatch.setattr(network_manager, "NM_DNSMASQ_LEASE_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    nm.remove_single_client_limit("wlo1")  # must not raise


def test_single_client_limit_is_simulated_and_never_touches_disk_in_simulate_mode(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    monkeypatch.setattr(network_manager, "NM_DNSMASQ_LEASE_DIR", str(tmp_path))
    nm = NetworkManager(simulate=True)
    nm.limit_ap_to_single_client()
    nm.remove_single_client_limit("wlo1")
    assert list(tmp_path.iterdir()) == []


def test_clear_stale_dhcp_lease_removes_the_file_directly(tmp_path, monkeypatch):
    """start() calls this directly now, before the AP even exists, not
    just remove_single_client_limit() after a join: a process killed
    before ever reaching that teardown (kill -9 on a stuck process is
    the real case, see docs/DEVELOPMENT_LOG.md) must not leave the next
    fresh AP's only DHCP slot blocked by a lease from the dead session."""
    import network_manager

    monkeypatch.setattr(network_manager, "NM_DNSMASQ_LEASE_DIR", str(tmp_path))
    lease_file = tmp_path / "dnsmasq-wlo1.leases"
    lease_file.write_text("1797168908 46:f2:5b:81:8d:4c 10.42.0.130 * 01:46:f2:5b:81:8d:4c\n")

    nm = NetworkManager(simulate=False)
    nm.clear_stale_dhcp_lease("wlo1")

    assert not lease_file.exists()


def test_clear_stale_dhcp_lease_is_a_no_op_in_simulate_mode(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "NM_DNSMASQ_LEASE_DIR", str(tmp_path))
    lease_file = tmp_path / "dnsmasq-wlo1.leases"
    lease_file.write_text("stale\n")

    nm = NetworkManager(simulate=True)
    nm.clear_stale_dhcp_lease("wlo1")  # must not touch anything in simulate mode

    assert lease_file.exists()


def test_remove_single_client_limit_clears_the_stale_dnsmasq_lease_file(tmp_path, monkeypatch):
    """Real-hardware finding: stop_access_point() deletes the AP
    connection, but NetworkManager's shared-mode dnsmasq lease database
    for the interface survives that untouched. Combined with
    dhcp-lease-max=1, one unexpired lease from an earlier AP session is
    enough to make dnsmasq refuse every DHCP request on a later one, so
    a phone associates at the Wi-Fi layer but never gets an IP. See
    docs/DEVELOPMENT_LOG.md for the real lease-file contents this was diagnosed from."""
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    monkeypatch.setattr(network_manager, "NM_DNSMASQ_LEASE_DIR", str(tmp_path))
    lease_file = tmp_path / "dnsmasq-wlo1.leases"
    lease_file.write_text("1797168908 46:f2:5b:81:8d:4c 10.42.0.130 * 01:46:f2:5b:81:8d:4c\n")

    nm = NetworkManager(simulate=False)
    nm.remove_single_client_limit("wlo1")

    assert not lease_file.exists()


def test_remove_single_client_limit_only_clears_the_named_interfaces_lease_file(tmp_path, monkeypatch):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    monkeypatch.setattr(network_manager, "NM_DNSMASQ_LEASE_DIR", str(tmp_path))
    other_lease_file = tmp_path / "dnsmasq-eth0.leases"
    other_lease_file.write_text("unrelated lease\n")

    nm = NetworkManager(simulate=False)
    nm.remove_single_client_limit("wlo1")

    assert other_lease_file.exists()


def test_remove_single_client_limit_lease_failure_is_logged_not_raised(tmp_path, monkeypatch, caplog):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    monkeypatch.setattr(network_manager, "NM_DNSMASQ_LEASE_DIR", str(tmp_path))
    (tmp_path / "dnsmasq-wlo1.leases").write_text("stale\n")

    nm = NetworkManager(simulate=False)
    with patch("network_manager.os.remove", side_effect=OSError("Permission denied")):
        with caplog.at_level("WARNING", logger="teton.network_manager"):
            nm.remove_single_client_limit("wlo1")  # must not raise
    assert "Could not clear stale DHCP lease database" in caplog.text


def test_limit_ap_to_single_client_failure_is_logged_not_raised(tmp_path, monkeypatch, caplog):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path / "does" / "not" / "exist"))
    nm = NetworkManager(simulate=False)
    with patch("network_manager.os.makedirs", side_effect=OSError("Permission denied")):
        with caplog.at_level("WARNING", logger="teton.network_manager"):
            nm.limit_ap_to_single_client()  # must not raise
    assert "Could not write single-client DHCP limit" in caplog.text


def test_remove_single_client_limit_failure_is_logged_not_raised(tmp_path, monkeypatch, caplog):
    import network_manager

    monkeypatch.setattr(network_manager, "DNSMASQ_HIJACK_DIR", str(tmp_path))
    monkeypatch.setattr(network_manager, "NM_DNSMASQ_LEASE_DIR", str(tmp_path))
    nm = NetworkManager(simulate=False)
    nm.limit_ap_to_single_client()
    with patch("network_manager.os.remove", side_effect=OSError("Permission denied")):
        with caplog.at_level("WARNING", logger="teton.network_manager"):
            nm.remove_single_client_limit("wlo1")  # must not raise
    assert "Could not remove single-client DHCP limit file" in caplog.text


# -- is_connection_active, used by device/button_listener.py's open-AP no-op --


def test_is_connection_active_true_when_nmcli_reports_activated():
    nm = NetworkManager(simulate=False)
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(stdout="activated\n", returncode=0),
    ):
        assert nm.is_connection_active("teton-provisioning-ap") is True


def test_is_connection_active_false_when_not_activated():
    nm = NetworkManager(simulate=False)
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(stdout="deactivated\n", returncode=0),
    ):
        assert nm.is_connection_active("teton-provisioning-ap") is False


def test_is_connection_active_false_when_connection_does_not_exist():
    nm = NetworkManager(simulate=False)
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(returncode=1, stderr="Error: unknown connection 'x'."),
    ):
        assert nm.is_connection_active("x") is False


def test_is_connection_active_always_false_in_simulate_mode():
    nm = NetworkManager(simulate=True)
    assert nm.is_connection_active("teton-provisioning-ap") is False


# -- delete_connection, factored out for ProvisioningSession.factory_reset() --


def test_delete_connection_calls_nmcli_with_the_given_name():
    nm = NetworkManager(simulate=False)
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(returncode=0),
    ) as mock_run:
        nm.delete_connection("teton-target-network")
    args = mock_run.call_args[0][0]
    assert args == ["nmcli", "connection", "delete", "teton-target-network"]


def test_delete_connection_missing_profile_is_not_logged_as_an_error(caplog):
    """The common case: nothing saved under this name to delete, the
    same best_effort contract as every other cleanup call in this
    module (see the best_effort section above)."""
    nm = NetworkManager(simulate=False)
    with patch(
        "network_manager.subprocess.run",
        return_value=_completed(returncode=1, stderr="Error: unknown connection 'teton-provisioning-ap'."),
    ):
        with caplog.at_level("DEBUG", logger="teton.network_manager"):
            nm.delete_connection("teton-provisioning-ap")  # must not raise
    assert not any(r.levelname == "ERROR" for r in caplog.records)
