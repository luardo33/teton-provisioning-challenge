"""
button_listener.py

Development-only stand-in for a physical GPIO push button, using a held
keyboard key read through the kernel's raw input layer (evdev), since
the laptop this runs on for testing has no GPIO header to wire a real
button to. THIS IS NOT PART OF THE SUBMISSION: the PIN-based flow in
app.py/provisioning_session.py is what ships and what was validated on
real hardware (see README.md and evidence/). This module exists on its
own branch to prove out the button-instead-of-PIN design documented as
future work in docs/ARCHITECTURE.md section 6, before deciding whether
it is ever worth replacing the PIN with it for real.

Design, matching docs/ARCHITECTURE.md section 6:
  - Hold 3-6 seconds: bring the setup AP up (idempotent: a no-op if it
    is already up, which it always is in this prototype, since nothing
    here yet changes app.py's current always-on-at-start behavior; see
    this module's own module-level docstring note below on scope).
  - Hold 6+ seconds: factory reset, the same effect as running
    scripts/factory_reset.sh by hand, via ProvisioningSession.factory_reset()
    plus "systemctl restart" to actually bring the AP back up under a
    fresh PIN/password/QR, the in-process equivalent of that script's
    own last step.
  - Released before 3 seconds: nothing. This is the debounce: an
    accidental brush of the key must not do anything at all.

The real production device (docs/ARCHITECTURE.md section 6) uses one
actual GPIO push button read through the kernel's gpio-keys driver or
similar, not a keyboard; evdev reports a GPIO button the exact same way
it reports a keyboard key (both are EV_KEY codes on an input device),
which is what makes this stand-in a reasonable proxy for the real
duration-classification logic, not just a toy.

classify_press() and iter_actions() below have no dependency on evdev
and no dependency on real hardware, so they are fully covered by
tests/test_button_listener.py without anything installed beyond what
the rest of this repo already needs. Only run()/main(), which actually
open a real input device, import evdev, and only when called, so
importing this module (for its testable functions, or from app.py
later if this is ever wired in) never requires evdev to be installed.
"""

from __future__ import annotations

import logging
import os
import subprocess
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


def _restart_service_into_setup_mode() -> None:
    """The in-process equivalent of scripts/factory_reset.sh's own last
    step. Deliberately a real "systemctl restart", not a reuse of
    app.py's own startup code in this same process: a fresh PIN, AP
    password, and QR are only generated by constructing a brand new
    ProvisioningSession (see app.py's module-level run()), which means
    the clean way to get one is for systemd to actually restart this
    unit, not to fake that in place. Best-effort: if this is not
    running under systemd at all (a bare `python3 button_listener.py`
    during development), this just logs and does nothing further,
    matching every other systemctl call already in this repo
    (scripts/build_deb.sh's postinst, scripts/factory_reset.sh)."""
    result = subprocess.run(
        ["systemctl", "restart", "teton-provisioning.service"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        logger.warning(
            "Could not restart teton-provisioning.service after a factory reset "
            "(not running under systemd right now?): %s",
            result.stderr.strip(),
        )


def _find_button_device(key_code: int = BUTTON_KEY_CODE):
    """Scans every /dev/input/eventN device for one that reports the
    given key code among its capabilities, so a technician does not
    have to know or pass the exact device node. Returns None if
    nothing matches (no keyboard attached, or running as a user without
    read access to /dev/input)."""
    import evdev

    for path in evdev.list_devices():
        device = evdev.InputDevice(path)
        key_codes = device.capabilities().get(evdev.ecodes.EV_KEY, [])
        if key_code in key_codes:
            return device
        device.close()
    return None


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
    """Entry point for running this standalone, alongside the real
    teton-provisioning.service, e.g. `sudo python3 button_listener.py`.
    Needs a live ProvisioningSession to call factory_reset() on; since
    this prototype runs as a separate process from app.py rather than
    a thread inside it (see this module's own top docstring on scope),
    it builds its own, simulate=False to match a real device, only for
    the purpose of having something to call factory_reset() on — the
    real device state it acts on (the provisioned marker, the saved
    nmcli connection profiles) is the same regardless of which process
    constructed the ProvisioningSession object that calls it.
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    import provisioning_session

    interface = os.environ.get("TETON_WIFI_INTERFACE", "wlan0")
    session = provisioning_session.ProvisioningSession(interface=interface, simulate=False)
    device_path = os.environ.get("TETON_BUTTON_DEVICE")

    def _open_ap() -> None:
        # Deliberately just a check, not a call to start_access_point():
        # that would generate a brand new random AP password on *this*
        # separate ProvisioningSession object (a different Python
        # object/process than the one app.py is actually running,
        # which already has the AP up under the password it already
        # printed) and overwrite the real AP's connection profile with
        # it, silently invalidating the password a technician may
        # already be looking at. Today's scope (this module's own top
        # docstring) is a true no-op here: confirm the AP is already
        # up, the same thing a real 3s button press would mostly be
        # confirming in the current always-on-AP architecture, and log
        # if it unexpectedly is not, rather than risk breaking a
        # running session to "fix" that from a second process.
        if session._nm.is_connection_active(provisioning_session.AP_CONNECTION_NAME):
            logger.info("Setup AP is already up, nothing to do")
        else:
            logger.warning(
                "Setup AP is not currently up. Bringing it up from here would need a "
                "fresh PIN/password printed somewhere a technician can see, which this "
                "prototype does not do (see this module's own top docstring); run "
                "scripts/factory_reset.sh or restart teton-provisioning.service instead."
            )

    def _factory_reset() -> None:
        session.factory_reset()
        _restart_service_into_setup_mode()

    run(on_open_ap=_open_ap, on_factory_reset=_factory_reset, device_path=device_path)


if __name__ == "__main__":
    main()
