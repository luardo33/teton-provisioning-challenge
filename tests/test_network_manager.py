import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

from network_manager import NetworkManager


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


def test_connect_to_network_waits_for_the_scan_before_joining():
    nm = NetworkManager(simulate=False)
    responses = [
        _completed(),  # connection delete (stale profile cleanup)
        _completed(),  # rescan, inside _wait_for_ssid
        _completed(stdout="Bunkeren\n"),  # wifi list, found immediately
        _completed(returncode=0),  # device wifi connect
        _completed(stdout="activated\n"),  # _wait_for_active poll
    ]
    with patch("network_manager.subprocess.run", side_effect=responses), patch(
        "network_manager.time.sleep"
    ):
        result = nm.connect_to_network("wlo1", "Bunkeren", "secret", timeout_s=5, scan_timeout_s=5)
    assert result is True


def test_connect_to_network_never_attempts_to_join_if_ssid_never_appears():
    """This is the regression this fix targets: failing fast and cleanly,
    without ever calling "device wifi connect" against a network nmcli
    cannot yet see, instead of a blind connect attempt that nmcli always
    rejects with "no network with SSID found" in that state."""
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
    assert not any(call[:3] == ["device", "wifi", "connect"] for call in calls)


def test_connect_to_network_simulate_mode_never_shells_out():
    nm = NetworkManager(simulate=True)
    with patch("network_manager.subprocess.run") as run_mock:
        result = nm.connect_to_network("wlan0", "AnySSID", "pw")
    assert result is True
    run_mock.assert_not_called()
