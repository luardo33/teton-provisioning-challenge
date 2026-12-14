"""
Guards against the shipped systemd/teton-button-watcher.service file
losing the properties that actually make it work as the "small,
separate, always-on watcher" docs/ARCHITECTURE.md section 6/7 (item 8)
calls for: no ConditionPathExists= gating (unlike
teton-provisioning.service, see that unit's own comment on this), and
Restart=always rather than Restart=on-failure (this process has no
clean "done, exit 0" case the way app.py does). Same "a test has to
exist and actually run" treatment as tests/test_systemd_unit.py gives
the provisioning unit.

feature/button-instead-of-pin branch, not part of the PIN-based
submission on master.
"""

import os
import shutil
import subprocess

UNIT_PATH = os.path.join(os.path.dirname(__file__), "..", "systemd", "teton-button-watcher.service")


def _read_unit() -> str:
    with open(UNIT_PATH, encoding="utf-8") as f:
        return f.read()


def test_unit_file_exists():
    assert os.path.isfile(UNIT_PATH)


def test_restarts_always_not_just_on_failure():
    """The real point of this unit: button_listener.run() only ever
    returns by crashing or losing its input device, there is no clean
    exit to not-restart-after the way teton-provisioning.service has.
    Restart=on-failure would still restart on a crash, but it would
    also silently NOT restart if the process ever exited 0 for any
    reason, leaving the device with no button watcher at all and no
    obvious symptom until someone tries the button and nothing happens."""
    unit = _read_unit()
    assert "Restart=always" in unit
    assert "Restart=on-failure" not in unit


def test_has_an_exec_start_and_an_install_target():
    unit = _read_unit()
    assert "ExecStart=" in unit
    assert "button_listener.py" in unit
    assert "WantedBy=multi-user.target" in unit


def test_is_not_gated_by_the_provisioned_marker():
    """Regression guard for the one property that actually matters
    here: unlike teton-provisioning.service, this unit must start
    whether or not the device is already provisioned, since its 6+s
    factory-reset action is the only way to get an already-provisioned
    device back into setup mode from the button (see
    docs/ARCHITECTURE.md section 6/7, item 8). A ConditionPathExists=
    copied in from the other unit by accident would silently disable
    the button on every already-provisioned device."""
    unit = _read_unit()
    assert "ConditionPathExists" not in unit


def test_runs_as_root_for_dev_input_access():
    """evdev needs to read /dev/input/eventN, and this unit also runs
    systemctl against teton-provisioning.service, same requirement as
    that unit's own User=root."""
    unit = _read_unit()
    assert "User=root" in unit


def test_stdout_is_unbuffered():
    unit = _read_unit()
    assert "Environment=PYTHONUNBUFFERED=1" in unit


def test_shares_the_same_env_file_as_the_provisioning_unit():
    """Deliberately the same /etc/teton-provisioning.env as
    teton-provisioning.service, not a second file: the two units must
    always agree on TETON_WIFI_INTERFACE, and one shared file is the
    only way that cannot drift between them."""
    unit = _read_unit()
    assert "EnvironmentFile=-/etc/teton-provisioning.env" in unit


def test_systemd_itself_accepts_the_unit_file():
    """Skips rather than fails if systemd-analyze is not installed,
    but actually runs it when available, same as
    tests/test_systemd_unit.py does for the other unit."""
    systemd_analyze = shutil.which("systemd-analyze")
    if not systemd_analyze:
        import pytest

        pytest.skip("systemd-analyze not available on this machine")

    result = subprocess.run([systemd_analyze, "verify", UNIT_PATH], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
