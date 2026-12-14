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

Design, matching docs/ARCHITECTURE.md section 6/7:
  - Hold 3-6 seconds: bring the setup AP up if it is not already up
    (systemctl start teton-provisioning.service, which runs app.py's
    normal startup, unchanged), or, if it is already up, extend its
    open window instead of trying to start it again (systemctl start
    on an already-running unit is a no-op, it would not reset app.py's
    own window clock; see app.py's _exit_after_ap_window_expires and
    its SIGUSR1 handler in run(), which this sends via
    "systemctl kill --signal=SIGUSR1"). AP_WINDOW_S in app.py (5
    minutes by default) is what makes this a bounded window rather
    than a standing one, which is what turns this 3-6s action from a
    no-op check (its first version, see docs/DEVELOPMENT_LOG.md) into
    an actual replacement for the PIN's "a human is at the device
    right now" property.
  - Hold 6+ seconds: factory reset, the same effect as running
    scripts/factory_reset.sh by hand, via ProvisioningSession.factory_reset()
    plus "systemctl restart" to actually bring the AP back up under a
    fresh PIN/password/QR, the in-process equivalent of that script's
    own last step. Deliberately immediate, not windowed by a further
    button press: factory reset is already a deliberate 6+s hold, and
    whoever just did that should see the device back in setup mode
    right away, not have to press again.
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


def _is_service_active(unit: str = "teton-provisioning.service") -> bool:
    """True if systemd reports the unit active right now. Used to
    decide, in _open_ap_window below, whether a 3-6s press should
    start the service fresh or just extend the window of one already
    running."""
    result = subprocess.run(
        ["systemctl", "is-active", "--quiet", unit],
        check=False,
    )
    return result.returncode == 0


def _open_ap_window(unit: str = "teton-provisioning.service") -> None:
    """The 3-6s button action: bring the setup AP up if it is not
    already up, or extend its open window if it is.

    "systemctl start" on a unit that is already active is a no-op; it
    does not re-run app.py's startup or reset its AP_WINDOW_S clock
    (device/app.py), so a second press while the AP is already up
    would otherwise do nothing useful, right when a technician taking
    a while is the one case this should help. "systemctl kill
    --signal=SIGUSR1" delivers that signal to the unit's own running
    process, which app.py's run() installs a handler for specifically
    to restart its window from that moment (see
    app.py._exit_after_ap_window_expires).

    Does not generate a fresh PIN/password/QR of its own, and does not
    construct a ProvisioningSession to do so: that would be a second,
    independent object/process from the one app.py is actually
    running, and calling anything like start_access_point() on it
    would silently overwrite the real AP's connection profile with a
    password nobody has seen printed anywhere (caught in this module's
    first draft, see docs/DEVELOPMENT_LOG.md). systemctl start/kill,
    acting on the one real service, has no such risk.
    """
    if _is_service_active(unit):
        result = subprocess.run(
            ["systemctl", "kill", "--signal=SIGUSR1", unit],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            logger.info("Setup AP already up, extended its open window instead of restarting it")
        else:
            logger.warning("Setup AP already up, but could not extend its window: %s", result.stderr.strip())
    else:
        result = subprocess.run(
            ["systemctl", "start", unit],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            logger.info("Setup AP was not up, started %s", unit)
        else:
            logger.warning("Could not start %s: %s", unit, result.stderr.strip())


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
    Needs a live ProvisioningSession only for the 6+s factory-reset
    action (session.factory_reset()); the 3-6s open-AP action
    (_open_ap_window above) acts on the real teton-provisioning.service
    unit directly through systemctl, not through a ProvisioningSession
    object of its own, for the reason _open_ap_window's own docstring
    explains. This prototype runs as a separate process from app.py
    rather than a thread inside it (see this module's own top docstring
    on scope); the session it builds here, simulate=False to match a
    real device, is only for the purpose of having something to call
    factory_reset() on, the real device state that method acts on (the
    provisioned marker, the saved nmcli connection profiles) is the
    same regardless of which process constructed the object that calls
    it.
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    import provisioning_session

    interface = os.environ.get("TETON_WIFI_INTERFACE", "wlan0")
    session = provisioning_session.ProvisioningSession(interface=interface, simulate=False)
    device_path = os.environ.get("TETON_BUTTON_DEVICE")

    def _factory_reset() -> None:
        session.factory_reset()
        _restart_service_into_setup_mode()

    run(on_open_ap=_open_ap_window, on_factory_reset=_factory_reset, device_path=device_path)


if __name__ == "__main__":
    main()
