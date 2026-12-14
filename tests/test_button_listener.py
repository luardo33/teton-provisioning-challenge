"""
Tests for device/button_listener.py's duration-classification logic
(classify_press, iter_actions). Deliberately does not import evdev and
does not need a real input device or root: run()/main(), the only
parts of that module that touch real hardware, import evdev lazily
inside themselves (see that module's own top docstring), so importing
button_listener here, and exercising everything below, works on any
machine this suite runs on, the same "no real hardware needed for the
logic itself" split as network_manager.py's --simulate mode.
"""

import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import button_listener
from button_listener import (
    FACTORY_RESET_HOLD_S,
    OPEN_AP_HOLD_S,
    classify_press,
    iter_actions,
)


def _completed(returncode=0, stderr=""):
    return MagicMock(returncode=returncode, stderr=stderr)


# -- classify_press --------------------------------------------------------


def test_classify_press_below_open_ap_threshold_is_none():
    assert classify_press(0.0) is None
    assert classify_press(1.5) is None
    assert classify_press(OPEN_AP_HOLD_S - 0.01) is None


def test_classify_press_at_or_above_open_ap_threshold_is_open_ap():
    assert classify_press(OPEN_AP_HOLD_S) == "open_ap"
    assert classify_press(4.5) == "open_ap"
    assert classify_press(FACTORY_RESET_HOLD_S - 0.01) == "open_ap"


def test_classify_press_at_or_above_factory_reset_threshold_is_factory_reset():
    assert classify_press(FACTORY_RESET_HOLD_S) == "factory_reset"
    assert classify_press(30.0) == "factory_reset"


# -- iter_actions ------------------------------------------------------------


def test_iter_actions_short_tap_yields_nothing():
    events = [(1, 0.0), (0, 0.4)]  # 0.4s, well under OPEN_AP_HOLD_S
    assert list(iter_actions(events)) == []


def test_iter_actions_open_ap_hold():
    events = [(1, 100.0), (0, 100.0 + OPEN_AP_HOLD_S + 0.5)]
    assert list(iter_actions(events)) == ["open_ap"]


def test_iter_actions_factory_reset_hold():
    events = [(1, 100.0), (0, 100.0 + FACTORY_RESET_HOLD_S + 0.5)]
    assert list(iter_actions(events)) == ["factory_reset"]


def test_iter_actions_several_presses_in_sequence():
    events = [
        (1, 0.0), (0, 0.2),                                   # tap, ignored
        (1, 10.0), (0, 10.0 + OPEN_AP_HOLD_S + 1),             # open_ap
        (1, 50.0), (0, 50.0 + FACTORY_RESET_HOLD_S + 1),       # factory_reset
    ]
    assert list(iter_actions(events)) == ["open_ap", "factory_reset"]


def test_iter_actions_ignores_autorepeat_value_without_resetting_press_start():
    """A held key reports repeated value=2 events while down (and some
    keyboards/drivers may also just repeat value=1); the duration must
    still be measured from the original key-down, not reset by these."""
    events = [
        (1, 0.0),
        (2, 1.0), (2, 2.0), (2, 3.0),  # autorepeat while still held
        (0, 0.0 + FACTORY_RESET_HOLD_S + 0.5),
    ]
    assert list(iter_actions(events)) == ["factory_reset"]


def test_iter_actions_ignores_a_second_key_down_while_already_held():
    """Some drivers report a plain repeated value=1 instead of value=2;
    must not restart the duration clock from the second one."""
    events = [
        (1, 0.0),
        (1, 1.0), (1, 2.0),  # repeated "down" while already down
        (0, 0.0 + FACTORY_RESET_HOLD_S + 0.5),
    ]
    assert list(iter_actions(events)) == ["factory_reset"]


def test_iter_actions_ignores_an_unmatched_key_up():
    """A key-up with no prior key-down (this module started listening
    mid-press) must be ignored, not raise and not corrupt later presses."""
    events = [
        (0, 0.0),  # unmatched key-up
        (1, 10.0), (0, 10.0 + OPEN_AP_HOLD_S + 1),  # a normal open_ap press after
    ]
    assert list(iter_actions(events)) == ["open_ap"]


# -- BUTTON_KEY_CODE must actually be KEY_F12 --------------------------------


def test_button_key_code_matches_evdev_key_f12_when_evdev_is_installed():
    evdev = __import__("pytest").importorskip("evdev")
    assert button_listener.BUTTON_KEY_CODE == evdev.ecodes.KEY_F12


# -- _is_service_active, _open_ap_window: the 3-6s action, now a real AP
# start/extend through systemctl rather than a read-only check (see
# docs/DEVELOPMENT_LOG.md on why the first version was just a check)


def test_is_service_active_true_when_systemctl_is_active_succeeds():
    with patch("button_listener.subprocess.run", return_value=_completed(returncode=0)):
        assert button_listener._is_service_active("teton-provisioning.service") is True


def test_is_service_active_false_when_systemctl_is_active_fails():
    with patch("button_listener.subprocess.run", return_value=_completed(returncode=3)):
        assert button_listener._is_service_active("teton-provisioning.service") is False


def test_open_ap_window_starts_the_service_when_not_already_active():
    with patch("button_listener.subprocess.run", return_value=_completed(returncode=0)) as mock_run:
        # First call is the is-active check (made to fail), second is
        # whichever action follows from that.
        mock_run.side_effect = [_completed(returncode=3), _completed(returncode=0)]
        button_listener._open_ap_window("teton-provisioning.service")

    assert mock_run.call_count == 2
    first_call_args = mock_run.call_args_list[0][0][0]
    second_call_args = mock_run.call_args_list[1][0][0]
    assert first_call_args[:2] == ["systemctl", "is-active"]
    assert second_call_args[:2] == ["systemctl", "start"]
    assert second_call_args[-1] == "teton-provisioning.service"


def test_open_ap_window_extends_instead_of_starting_when_already_active():
    with patch("button_listener.subprocess.run") as mock_run:
        mock_run.side_effect = [_completed(returncode=0), _completed(returncode=0)]
        button_listener._open_ap_window("teton-provisioning.service")

    assert mock_run.call_count == 2
    second_call_args = mock_run.call_args_list[1][0][0]
    assert second_call_args[:2] == ["systemctl", "kill"]
    assert "--signal=SIGUSR1" in second_call_args
    assert second_call_args[-1] == "teton-provisioning.service"


def test_open_ap_window_logs_a_warning_if_the_start_itself_fails(caplog):
    with patch("button_listener.subprocess.run") as mock_run:
        mock_run.side_effect = [_completed(returncode=3), _completed(returncode=1, stderr="nope")]
        with caplog.at_level("WARNING"):
            button_listener._open_ap_window("teton-provisioning.service")

    assert "could not" in caplog.text.lower()
