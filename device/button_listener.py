"""
button_listener.py

Development-only stand-in for a physical GPIO push button, using a held
keyboard key read through the kernel's raw input layer (evdev), since
the laptop this runs on for testing has no GPIO header to wire a real
button to. THIS IS NOT PART OF THE SUBMISSION: the PIN-based flow on
master is what ships and what was validated on real hardware (see
README.md and evidence/). This module exists on its own branch to
prove out the button-instead-of-PIN design documented as future work
in docs/ARCHITECTURE.md section 6. On this branch, the PIN credential
check has now actually been removed from app.py/provisioning_session.py
(see docs/DEVELOPMENT_LOG.md): the button's own physical-presence
guarantee replaces it here, not just in theory. Whether that is ever
worth merging into what ships on master is still undecided; this
branch exists to validate the idea on real hardware first.

This module is now also the device's one always-on entry point
(systemd/teton-provisioning.service's ExecStart, this branch), not a
second process alongside app.py: Orchestrator below calls
app.start_attempt() in-process to actually bring the AP up, instead of
shelling out to systemctl against a separately-running app.py. An
earlier version of this ran as two separate systemd units coordinating
over systemctl calls and a SIGUSR1 signal; see docs/DEVELOPMENT_LOG.md
for why that was dropped in favor of this.

Design, matching docs/ARCHITECTURE.md section 6/7/8:
  - Hold 3-6 seconds: bring the setup AP up if no attempt is already
    running (Orchestrator.open_ap() calls app.start_attempt()), or, if
    one is, extend its open window instead of starting a second one on
    top of it (Attempt.extend_window(), app.py's
    _exit_after_ap_window_expires). AP_WINDOW_S in app.py (5 minutes by
    default) is what makes this a bounded window rather than a
    standing one, which is what turns this 3-6s action from a no-op
    check (its first version, see docs/DEVELOPMENT_LOG.md) into an
    actual replacement for the PIN's "a human is at the device right
    now" property. Does nothing at all if the device is already
    provisioned (_is_provisioned()): see that function's own docstring
    for why this always-on process has to enforce that itself, instead
    of relying on the boot-time gate master's one-shot service uses.
  - Hold 6+ seconds: factory reset
    (Orchestrator.factory_reset()). Stops any attempt that happens to
    be running (Attempt.stop()), then the same effect as running
    scripts/factory_reset.sh by hand
    (ProvisioningSession.factory_reset(): removes the provisioned
    marker and the saved connection profiles). Deliberately does NOT
    bring the AP back up itself: that would reopen it without going
    through the same 3-6s gesture every other case needs, see
    docs/DEVELOPMENT_LOG.md for the exact bug this fixes. The device is
    left exactly as a never-provisioned one: no AP, waiting for the
    next button press to open it, same as any other case.
  - Released before 3 seconds: nothing. This is the debounce: an
    accidental brush of the key must not do anything at all.

The real production device (docs/ARCHITECTURE.md section 6) uses one
actual GPIO push button read through the kernel's gpio-keys driver or
similar, not a keyboard; evdev reports a GPIO button the exact same way
it reports a keyboard key (both are EV_KEY codes on an input device),
which is what makes this stand-in a reasonable proxy for the real
duration-classification logic, not just a toy.

classify_press(), iter_actions(), Orchestrator, and
_pick_preferred_device below have no dependency on evdev and no
dependency on real hardware, so they are fully covered by
tests/test_button_listener.py without anything installed beyond what
the rest of this repo already needs (_pick_preferred_device's tests
pass plain stand-in objects with just a `.name` attribute, not real
evdev.InputDevice instances).
Orchestrator also does not import app.py (Flask, cryptography,
werkzeug and all) at module load time: _start_attempt() below imports
it lazily, the first time the button is actually pressed, so this
always-on process stays light while idle, only paying for that import
once it is actually needed. Only run()/main() and _find_button_device,
which actually open real input devices, import evdev, and only when
called, so importing this module (for its testable functions) never
requires evdev to be installed either.
"""

from __future__ import annotations

import logging
import os
from typing import Callable, Iterable, Optional, Tuple

logger = logging.getLogger("teton.button_listener")

# How long the button must be held before each action fires. Matches
# docs/ARCHITECTURE.md section 6's own numbers exactly; change one
# place, not two, if these are ever retuned.
OPEN_AP_HOLD_S = 3.0
FACTORY_RESET_HOLD_S = 6.0

# KEY_F12 in Linux's input-event-codes.h (0x58 / 88 decimal). Hardcoded
# as an int, not imported from evdev.ecodes, so this module's constants
# are readable without evdev installed; run()/main() below still use
# evdev.ecodes.KEY_F12 directly when actually opening a device, and
# tests/test_button_listener.py checks the two stay equal to each
# other, not just that this number is correct in isolation.
BUTTON_KEY_CODE = 88

Action = Optional[str]  # "open_ap" | "factory_reset" | None


def classify_press(duration_s: float) -> Action:
    """Maps a single press-and-release duration to the action it should
    trigger, or None for anything too short to mean anything (the
    debounce: an accidental tap of the key must do nothing). The two
    thresholds are checked longest-first so a 6+ second hold is never
    also reported as "open_ap", which would otherwise also be true
    since it is a superset condition (duration_s >= OPEN_AP_HOLD_S)."""
    if duration_s >= FACTORY_RESET_HOLD_S:
        return "factory_reset"
    if duration_s >= OPEN_AP_HOLD_S:
        return "open_ap"
    return None


def iter_actions(events: Iterable[Tuple[int, float]]) -> Iterable[Action]:
    """events is an iterable of (value, timestamp_s) pairs, already
    filtered down to just the one button's key code: value 1 is a
    key-down, value 0 is a key-up, matching evdev's own InputEvent
    value convention for EV_KEY (a repeat is reported as value 2, see
    the "ignore" branch below). timestamp_s is seconds, any monotonic
    clock, matching evdev's own InputEvent.timestamp().

    Yields one Action per key-up that completes a press, skipping
    anything classify_press() maps to None, so a caller can iterate
    this and only ever see something it actually needs to act on.

    Deliberately tolerant of a malformed or partial event stream (a
    key-up with no matching key-down yet, because this module started
    listening mid-press; a second key-down while already down, which
    normal key-repeat would otherwise produce) rather than raising,
    since a real input device occasionally produces exactly these
    shapes and this is meant to run unattended for the life of the
    process, not crash on the first odd event.
    """
    press_start: Optional[float] = None
    for value, timestamp in events:
        if value == 1:
            if press_start is None:
                press_start = timestamp
            # else: already down (key-repeat), ignore; press_start stays
            # at the original key-down time so duration is still measured
            # from when the button was first pressed, not from the most
            # recent repeat event.
        elif value == 0:
            if press_start is not None:
                duration = timestamp - press_start
                press_start = None
                action = classify_press(duration)
                if action is not None:
                    yield action
            # else: a key-up with no matching key-down seen, ignore.
        # else: value == 2 (autorepeat) carries no new information here,
        # ignore.


def _start_attempt():
    """Thin, monkeypatchable wrapper around app.start_attempt(), so
    Orchestrator's own tests exercise its bookkeeping without needing
    the real Flask/cryptography/werkzeug stack those tests have no
    reason to touch. This is also where that stack is actually
    imported, lazily, the first time the button is pressed rather than
    at process startup (see this module's own top docstring): `import
    app` triggers app.py's module-level Flask app/route construction,
    so deferring it to here instead of this module's own top-level
    imports is what keeps this always-on process light while idle."""
    import app

    return app.start_attempt()


def _is_provisioned() -> bool:
    """True once this device has successfully joined a real network and
    provisioning_session.py's _mark_provisioned() wrote its marker
    file. Imported lazily, same reason as _do_factory_reset below:
    this process stays light until a button press actually needs the
    answer, and provisioning_session alone (cryptography, but no
    Flask/werkzeug) is far lighter than app.py's full stack
    (_start_attempt above).

    This is what open_ap() below checks before starting a new
    attempt on an already-provisioned device. On master (the
    PIN-based submission that ships), the equivalent guarantee comes
    from systemd/teton-provisioning.service's boot-time
    ConditionPathExists=, which never even starts the service once
    this marker exists. This branch's service is always on, to watch
    the button, so there is no boot-time gate to rely on; this check
    is what replaces it, enforced per button press instead of per
    boot. See docs/DEVELOPMENT_LOG.md for the gap this closes: an
    earlier version of this method started a fresh attempt on any
    3-6s press regardless of provisioned state, which let anyone who
    could touch the button pull an already-working device back into
    setup mode."""
    import provisioning_session

    return os.path.exists(provisioning_session.PROVISIONED_MARKER_PATH)


def _do_factory_reset(interface: str) -> None:
    """A throwaway ProvisioningSession purely to call .factory_reset()
    on (removes the provisioned marker and the saved connection
    profiles; see provisioning_session.py). Never calls .start() on
    it, so it never touches the real AP itself and cannot overwrite a
    still-running attempt's own connection profile out from under it
    (the risk an earlier version of this module's open-AP action hit,
    see docs/DEVELOPMENT_LOG.md); Orchestrator.factory_reset() below
    stops any running attempt first anyway, through its own Attempt
    handle, before this is even called."""
    import provisioning_session

    provisioning_session.ProvisioningSession(interface=interface, simulate=False).factory_reset()


class Orchestrator:
    """Tracks the one active provisioning attempt (or None) across
    repeated button presses, for the life of this one always-on
    process. Replaces the systemctl/SIGUSR1 coordination an earlier
    version of this needed to reach app.py running as a second,
    separately-started process; see docs/DEVELOPMENT_LOG.md."""

    def __init__(self) -> None:
        self._attempt = None

    def _attempt_is_running(self) -> bool:
        return self._attempt is not None and self._attempt.is_running()

    def open_ap(self) -> None:
        """The 3-6s button action: bring the setup AP up if no attempt
        is already running, or extend its open window if one is.
        Checking is_running() (rather than always starting a fresh
        one) is what makes a second press while the AP is already up
        extend it instead of silently replacing its session, keys, and
        AP password out from under whoever is mid-attempt on the
        previous one.

        If the device is already provisioned, this does nothing at
        all (see _is_provisioned()'s own docstring for why this check
        exists and what it replaces). The only way back into a state
        where this starts a new attempt is factory_reset() below,
        which clears the marker this checks."""
        if self._attempt_is_running():
            self._attempt.extend_window()
            logger.info("Setup AP already up, extended its open window instead of starting a new one")
            return
        if _is_provisioned():
            logger.info(
                "Device is already provisioned, ignoring open-AP press. "
                "Factory reset (6+s) first to reconfigure."
            )
            return
        logger.info("Setup AP was not up, starting a new provisioning attempt")
        self._attempt = _start_attempt()

    def factory_reset(self, interface: str) -> None:
        """The 6+s button action. Stops any attempt that happens to be
        running right now, then clears the provisioned marker and
        saved connection profiles. Deliberately does not start a new
        attempt itself: the device is left exactly as a
        never-provisioned one, AP down, waiting for the next 3-6s
        press to open it, same as any other case (see this module's
        own top docstring for the bug this fixes relative to an
        earlier version that reopened the AP immediately here)."""
        if self._attempt_is_running():
            logger.info("Stopping the in-progress provisioning attempt for the factory reset")
            self._attempt.stop()
        _do_factory_reset(interface)
        self._attempt = None
        logger.info(
            "Factory reset done. Device is back in setup mode, waiting for the next "
            "button press to open the AP again."
        )


# Real-hardware finding, not a guess: a touchpad vendor's auxiliary
# HID "keyboard" interface, seen on a real test laptop as
# "ELAN1400:00 04F3:30AD Keyboard", declared KEY_F12 among its
# capabilities without ever actually emitting it (likely over-
# declaring the full standard keyboard usage table the way combo
# touchpad/hotkey chips often do), and enumerated before the real
# keyboard. A plain first-match scan picked it, and the button never
# worked until TETON_BUTTON_DEVICE was set by hand. "AT Translated
# Set 2 keyboard" is the name Linux's legacy i8042/atkbd driver gives
# a laptop's actual built-in keyboard on virtually every x86 machine,
# so _pick_preferred_device below prefers a candidate with this exact
# name over any other candidate, when both report the button's key
# code. See docs/DEVELOPMENT_LOG.md for the real-hardware session
# this came from.
PREFERRED_DEVICE_NAMES = ("AT Translated Set 2 keyboard",)


def _pick_preferred_device(candidates):
    """candidates is a non-empty list of already-matching devices
    (anything with a `.name` attribute; real use passes
    evdev.InputDevice objects, tests pass plain stand-ins, since this
    function never touches evdev itself). Returns the one whose name
    is in PREFERRED_DEVICE_NAMES if any is, else the first candidate,
    unchanged from this module's original behavior, so an unfamiliar
    machine with no known false-positive device falls back to exactly
    what it did before this fix. TETON_BUTTON_DEVICE remains the
    escape hatch for a machine this still picks wrong on."""
    for device in candidates:
        if device.name in PREFERRED_DEVICE_NAMES:
            return device
    return candidates[0]


def _find_button_device(key_code: int = BUTTON_KEY_CODE):
    """Scans every /dev/input/eventN device for ones that report the
    given key code among their capabilities, so a technician does not
    have to know or pass the exact device node, then hands anything
    that matched to _pick_preferred_device to break a tie between more
    than one. Returns None if nothing matches (no keyboard attached,
    or running as a user without read access to /dev/input)."""
    import evdev

    candidates = []
    for path in evdev.list_devices():
        device = evdev.InputDevice(path)
        key_codes = device.capabilities().get(evdev.ecodes.EV_KEY, [])
        if key_code in key_codes:
            candidates.append(device)
        else:
            device.close()

    if not candidates:
        return None

    chosen = _pick_preferred_device(candidates)
    for device in candidates:
        if device is not chosen:
            device.close()
    return chosen


def run(
    on_open_ap: Callable[[], None],
    on_factory_reset: Callable[[], None],
    device_path: Optional[str] = None,
) -> None:
    """Blocks forever, reading real input events and dispatching
    actions as classify_press()/iter_actions() above decide. Only this
    function (and _find_button_device) ever import evdev or touch a
    real device; everything above is plain Python, testable without
    either. device_path overrides auto-detection (TETON_BUTTON_DEVICE
    env var, see main()), for a machine with more than one device
    reporting this key code, or for pointing this at a specific node
    directly instead of scanning."""
    import evdev

    key_code = evdev.ecodes.KEY_F12
    assert key_code == BUTTON_KEY_CODE, "evdev.ecodes.KEY_F12 no longer matches this module's own BUTTON_KEY_CODE"

    device = evdev.InputDevice(device_path) if device_path else _find_button_device(key_code)
    if device is None:
        raise RuntimeError(
            "No input device reporting KEY_F12 was found. Set TETON_BUTTON_DEVICE "
            "to a specific /dev/input/eventN path, or check that this process can "
            "read /dev/input (usually needs root, same as the nmcli calls elsewhere "
            "in this repo)."
        )

    logger.info(
        "Listening for a held F12 on %s (%s) — development-only button prototype, "
        "see docs/ARCHITECTURE.md section 6, not part of the submission",
        device.path,
        device.name,
    )

    def _events():
        for event in device.read_loop():
            if event.type == evdev.ecodes.EV_KEY and event.code == key_code:
                yield event.value, event.timestamp()

    for action in iter_actions(_events()):
        if action == "open_ap":
            logger.info("Button held %.0f-%.0fs: open-AP action triggered", OPEN_AP_HOLD_S, FACTORY_RESET_HOLD_S)
            on_open_ap()
        elif action == "factory_reset":
            logger.info("Button held %.0f+s: factory-reset action triggered", FACTORY_RESET_HOLD_S)
            on_factory_reset()


def main() -> None:
    """Entry point for this module as the device's one always-on
    process (systemd/teton-provisioning.service's ExecStart, this
    branch): `sudo python3 button_listener.py`. Builds one
    Orchestrator for the life of this process and wires its two
    methods to the button's two actions; see this module's own top
    docstring for why this, not app.py, is what systemd starts now."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    interface = os.environ.get("TETON_WIFI_INTERFACE", "wlan0")
    device_path = os.environ.get("TETON_BUTTON_DEVICE")
    orchestrator = Orchestrator()

    run(
        on_open_ap=orchestrator.open_ap,
        on_factory_reset=lambda: orchestrator.factory_reset(interface),
        device_path=device_path,
    )


if __name__ == "__main__":
    main()
