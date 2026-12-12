"""
Guards against the shipped systemd/teton-provisioning.service file
silently losing the one thing it exists for (Restart=on-failure) or
breaking its own syntax in a future edit. Not application code, but a
real repo artifact a technician will actually install, so it gets the
same "a test has to exist and actually run" treatment as everything
else (see CLAUDE.md's quality gates).
"""

import os
import shutil
import subprocess

UNIT_PATH = os.path.join(os.path.dirname(__file__), "..", "systemd", "teton-provisioning.service")


def _read_unit() -> str:
    with open(UNIT_PATH, encoding="utf-8") as f:
        return f.read()


def test_unit_file_exists():
    assert os.path.isfile(UNIT_PATH)


def test_restarts_on_failure():
    """The actual point of this file. If this line is ever removed by
    accident in a future edit, the service silently stops restarting
    itself on a crash, which is the whole reason it exists."""
    unit = _read_unit()
    assert "Restart=on-failure" in unit


def test_has_an_exec_start_and_an_install_target():
    unit = _read_unit()
    assert "ExecStart=" in unit
    assert "WantedBy=multi-user.target" in unit


def test_waits_for_networkmanager():
    """app.py's startup calls into nmcli before it can serve anything;
    starting before NetworkManager is up would just fail immediately."""
    unit = _read_unit()
    assert "NetworkManager.service" in unit


def test_runs_as_root_matching_nmcli_and_port_80_requirements():
    unit = _read_unit()
    assert "User=root" in unit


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
