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

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import button_listener
from button_listener import (
    FACTORY_RESET_HOLD_S,
    OPEN_AP_HOLD_S,
    Orchestrator,
    classify_press,
    iter_actions,
)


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


# -- _pick_preferred_device: breaks a tie between several input
# devices that all report the button's key code, found necessary on
# real hardware where a touchpad vendor's auxiliary HID "keyboard"
# interface declared KEY_F12 without ever emitting it (see
# docs/DEVELOPMENT_LOG.md). Takes plain stand-ins with just a `.name`
# attribute, not real evdev.InputDevice objects, so this needs no
# evdev install and no real hardware either.


class _FakeInputDevice:
    def __init__(self, name):
        self.name = name


def test_pick_preferred_device_prefers_the_known_real_keyboard_name():
    elan = _FakeInputDevice("ELAN1400:00 04F3:30AD Keyboard")
    real = _FakeInputDevice("AT Translated Set 2 keyboard")

    assert button_listener._pick_preferred_device([elan, real]) is real
    assert button_listener._pick_preferred_device([real, elan]) is real


def test_pick_preferred_device_falls_back_to_the_first_candidate_when_none_match():
    """Unchanged from this module's original behavior on a machine
    with no known false-positive device: the only information
    available is enumeration order, same as before this fix."""
    first = _FakeInputDevice("Some Unrecognized Keyboard")
    second = _FakeInputDevice("Yet Another Device")

    assert button_listener._pick_preferred_device([first, second]) is first


def test_pick_preferred_device_handles_a_single_candidate():
    only = _FakeInputDevice("Whatever This Machine Calls It")

    assert button_listener._pick_preferred_device([only]) is only


# -- Orchestrator: tracks the one active attempt (or None) across
# repeated button presses, now in-process rather than through
# systemctl against a second, separately-running app.py (see
# docs/DEVELOPMENT_LOG.md on why that earlier design was dropped)


class _FakeAttempt:
    """Stands in for app.Attempt: a real one needs the actual Flask/
    cryptography stack Orchestrator is deliberately decoupled from
    (see _start_attempt's own docstring); these tests only care that
    Orchestrator calls the right methods on whatever start_attempt()
    handed it, not how a real Attempt implements them."""

    def __init__(self, running=True):
        self._running = running
        self.extend_window_calls = 0
        self.stop_calls = 0

    def is_running(self):
        return self._running

    def extend_window(self):
        self.extend_window_calls += 1

    def stop(self):
        self.stop_calls += 1
        self._running = False


def test_open_ap_starts_a_new_attempt_when_none_is_running(monkeypatch):
    fake = _FakeAttempt()
    monkeypatch.setattr(button_listener, "_start_attempt", lambda: fake)
    orchestrator = Orchestrator()

    orchestrator.open_ap()

    assert orchestrator._attempt is fake


def test_open_ap_extends_instead_of_starting_a_new_attempt_when_one_is_already_running(monkeypatch):
    running = _FakeAttempt(running=True)
    started_a_new_one = []
    monkeypatch.setattr(button_listener, "_start_attempt", lambda: started_a_new_one.append(1))
    orchestrator = Orchestrator()
    orchestrator._attempt = running

    orchestrator.open_ap()

    assert running.extend_window_calls == 1
    assert started_a_new_one == []


def test_open_ap_starts_fresh_if_the_previous_attempt_already_finished(monkeypatch):
    finished = _FakeAttempt(running=False)
    fresh = _FakeAttempt()
    monkeypatch.setattr(button_listener, "_start_attempt", lambda: fresh)
    orchestrator = Orchestrator()
    orchestrator._attempt = finished

    orchestrator.open_ap()

    assert finished.extend_window_calls == 0
    assert orchestrator._attempt is fresh


def test_open_ap_does_nothing_when_the_device_is_already_provisioned(monkeypatch):
    # Imported here, not at module level: see conftest.py's own
    # autouse fixture docstring for why a module-level import of this
    # name can go stale partway through the suite.
    import provisioning_session

    with open(provisioning_session.PROVISIONED_MARKER_PATH, "w", encoding="utf-8") as f:
        f.write("provisioned\n")
    started_a_new_one = []
    monkeypatch.setattr(button_listener, "_start_attempt", lambda: started_a_new_one.append(1))
    orchestrator = Orchestrator()

    orchestrator.open_ap()

    assert started_a_new_one == []
    assert orchestrator._attempt is None


def test_open_ap_still_extends_a_running_attempt_even_if_already_provisioned(monkeypatch):
    """Belt and braces: the running check comes first in open_ap(), so
    a legitimate in-progress attempt is never cut short by this marker
    check, even in the edge case where both happen to be true at
    once."""
    import provisioning_session

    running = _FakeAttempt(running=True)
    started_a_new_one = []
    monkeypatch.setattr(button_listener, "_start_attempt", lambda: started_a_new_one.append(1))
    orchestrator = Orchestrator()
    orchestrator._attempt = running

    with open(provisioning_session.PROVISIONED_MARKER_PATH, "w", encoding="utf-8") as f:
        f.write("provisioned\n")

    orchestrator.open_ap()

    assert running.extend_window_calls == 1
    assert started_a_new_one == []


def test_open_ap_works_again_once_the_provisioned_marker_is_gone(monkeypatch):
    """Ties open_ap()'s gate to factory_reset()'s own effect: once the
    marker this checks is removed, a 3-6s press starts a fresh attempt
    again, same as a never-provisioned device."""
    import provisioning_session

    with open(provisioning_session.PROVISIONED_MARKER_PATH, "w", encoding="utf-8") as f:
        f.write("provisioned\n")
    fresh = _FakeAttempt()
    monkeypatch.setattr(button_listener, "_start_attempt", lambda: fresh)
    orchestrator = Orchestrator()

    orchestrator.open_ap()  # blocked, still provisioned
    assert orchestrator._attempt is None

    os.remove(provisioning_session.PROVISIONED_MARKER_PATH)
    orchestrator.open_ap()  # marker gone, starts fresh

    assert orchestrator._attempt is fresh


def test_factory_reset_stops_a_running_attempt_before_clearing_state(monkeypatch):
    running = _FakeAttempt(running=True)
    reset_calls = []
    monkeypatch.setattr(button_listener, "_do_factory_reset", reset_calls.append)
    orchestrator = Orchestrator()
    orchestrator._attempt = running

    orchestrator.factory_reset("wlo1")

    assert running.stop_calls == 1
    assert reset_calls == ["wlo1"]
    assert orchestrator._attempt is None


def test_factory_reset_tolerates_no_attempt_having_ever_run(monkeypatch):
    reset_calls = []
    monkeypatch.setattr(button_listener, "_do_factory_reset", reset_calls.append)
    orchestrator = Orchestrator()

    orchestrator.factory_reset("wlo1")  # must not raise

    assert reset_calls == ["wlo1"]
    assert orchestrator._attempt is None


def test_factory_reset_does_not_stop_an_attempt_that_already_finished_on_its_own(monkeypatch):
    finished = _FakeAttempt(running=False)
    monkeypatch.setattr(button_listener, "_do_factory_reset", lambda interface: None)
    orchestrator = Orchestrator()
    orchestrator._attempt = finished

    orchestrator.factory_reset("wlo1")

    assert finished.stop_calls == 0
    assert orchestrator._attempt is None
