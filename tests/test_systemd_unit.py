"""
Guards against the shipped systemd/teton-provisioning.service file
silently losing the properties that actually make it work as this
branch's one always-on unit (Restart=always, no ConditionPathExists=
gating it to only unprovisioned devices, an ExecStart pointing at
button_listener.py, not app.py directly) or breaking its own syntax in
a future edit. An earlier version of this branch packaged a second,
separate always-on watcher unit with its own test file for these same
properties; both were folded into this one unit and this one test
file when button_listener.py became the thing systemd itself starts,
see docs/DEVELOPMENT_LOG.md. Not application code, but a real repo
artifact a technician will actually install, so it gets the same "a
test has to exist and actually run" treatment as everything else (see
CLAUDE.md's quality gates).
"""

import os
import shutil
import subprocess

UNIT_PATH = os.path.join(os.path.dirname(__file__), "..", "systemd", "teton-provisioning.service")
ENV_EXAMPLE_PATH = os.path.join(
    os.path.dirname(__file__), "..", "systemd", "teton-provisioning.env.example"
)


def _read_unit() -> str:
    with open(UNIT_PATH, encoding="utf-8") as f:
        return f.read()


def _read_env_example() -> str:
    with open(ENV_EXAMPLE_PATH, encoding="utf-8") as f:
        return f.read()


def test_unit_file_exists():
    assert os.path.isfile(UNIT_PATH)


def test_restarts_always_not_just_on_failure():
    """button_listener.run() (this unit's own ExecStart) only ever
    returns by crashing or losing its input device; there is no clean
    "done, exit 0" case to not-restart-after the way a one-shot
    provisioning attempt used to have. Restart=on-failure would still
    restart on a crash, but would also silently NOT restart on a clean
    exit, leaving the device with no button watcher at all and no
    obvious symptom until someone tries the button and nothing
    happens."""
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
    here: this unit must start whether or not the device is already
    provisioned, since its 6+s factory-reset action is the only way to
    get an already-provisioned device back into setup mode from the
    button (see docs/ARCHITECTURE.md section 6/7/8). A
    ConditionPathExists= copied in from an earlier, provisioning-only
    version of this unit would silently disable the button on every
    already-provisioned device."""
    unit = _read_unit()
    assert "ConditionPathExists" not in unit


def test_waits_for_networkmanager():
    """app.py's startup calls into nmcli before it can serve anything;
    starting before NetworkManager is up would just fail immediately."""
    unit = _read_unit()
    assert "NetworkManager.service" in unit


def test_runs_as_root_matching_nmcli_and_port_80_requirements():
    unit = _read_unit()
    assert "User=root" in unit


def test_production_default_is_not_simulate_mode():
    """A packaged, production unit must default to driving the real
    nmcli calls. Simulate mode is a bench-diagnostics override that
    belongs in the per-unit env file (see
    test_interface_name_is_not_hardcoded_in_the_shipped_unit below),
    never the baked-in default."""
    unit = _read_unit()
    assert "Environment=TETON_SIMULATE=0" in unit


def test_stdout_is_unbuffered():
    """Caught on real hardware the first time this unit actually ran
    under systemd: stdout is a pipe to journald there, never a tty, so
    Python fully buffers it instead of flushing per line. Without this,
    app.py's startup banner, the only place the setup AP's password,
    fingerprint, and PIN are shown, can sit unflushed for as long as the
    process runs waiting for a configurator, invisible in `journalctl`
    the whole time. device/app.py's own print() calls were also given
    flush=True as a second, independent fix."""
    unit = _read_unit()
    assert "Environment=PYTHONUNBUFFERED=1" in unit


def test_interface_name_is_not_hardcoded_in_the_shipped_unit():
    """Regression guard for the original design: this unit used to
    hardcode Environment=TETON_WIFI_INTERFACE=wlan0 and told the
    installer to hand-edit it per machine. That does not survive being
    packaged once (a Yocto recipe shipping one .service file for an
    entire fleet image), so the interface name must come from the
    optional per-unit EnvironmentFile instead, not be baked in here."""
    unit = _read_unit()
    assert "Environment=TETON_WIFI_INTERFACE" not in unit
    assert "EnvironmentFile=-/etc/teton-provisioning.env" in unit


def test_env_example_file_exists_and_documents_the_interface_variable():
    assert os.path.isfile(ENV_EXAMPLE_PATH)
    assert "TETON_WIFI_INTERFACE=" in _read_env_example()


def test_systemd_itself_accepts_the_unit_file():
    """Skips rather than fails if systemd-analyze is not installed (not
    every machine running this test suite has it), but actually runs it
    when available instead of only checking for specific lines above."""
    systemd_analyze = shutil.which("systemd-analyze")
    if not systemd_analyze:
        import pytest

        pytest.skip("systemd-analyze not available on this machine")

    result = subprocess.run(
        [systemd_analyze, "verify", UNIT_PATH], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
