"""
scripts/factory_reset.sh has no pure logic to call into (it is a thin
wrapper around rm/nmcli/systemctl, meaningless to run against a real
system from this test suite), so what is actually worth guarding here
is syntax validity and that it has not silently drifted from the two
values it must match exactly: provisioning_session.PROVISIONED_MARKER_PATH
and network_manager.TARGET_CONNECTION_NAME. A reset script that deletes
the wrong connection name, or checks the wrong marker path, silently
does nothing useful.
"""

import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))
import network_manager  # noqa: E402
import provisioning_session  # noqa: E402

SCRIPT_PATH = os.path.join(os.path.dirname(__file__), "..", "scripts", "factory_reset.sh")


def _read_script() -> str:
    with open(SCRIPT_PATH, encoding="utf-8") as f:
        return f.read()


def test_script_exists_and_is_executable():
    assert os.path.isfile(SCRIPT_PATH)
    assert os.access(SCRIPT_PATH, os.X_OK)


def test_script_syntax_is_valid():
    bash = shutil.which("bash")
    if not bash:
        import pytest

        pytest.skip("bash not available on this machine")

    result = subprocess.run([bash, "-n", SCRIPT_PATH], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_marker_path_default_matches_provisioning_session():
    script = _read_script()
    assert f'TETON_PROVISIONED_MARKER:-{provisioning_session.DEFAULT_PROVISIONED_MARKER_PATH}' in script


def test_target_connection_name_matches_network_manager():
    script = _read_script()
    assert network_manager.TARGET_CONNECTION_NAME in script


def test_ap_connection_name_matches_network_manager():
    """The script must also remove the setup-AP connection, not just the
    target-network one, for the case where it is run after app.py was
    killed before anyone ever submitted credentials (app.py has no
    signal handler, so stop_access_point() never ran, see
    network_manager.connect_to_network's docstring). A reset that misses
    this leaves a stray AP broadcasting indefinitely."""
    script = _read_script()
    assert network_manager.AP_CONNECTION_NAME in script
    assert script.count("nmcli connection delete") == 2


def test_refuses_to_run_without_root_before_anything_destructive():
    """A non-root run would fail confusingly partway through (rm of a
    root-owned file, nmcli and systemctl needing privileges), rather
    than refusing up front with a clear message. Running the script
    unprivileged to prove this is not portable across sandboxes (this
    suite may itself already be running as root); instead confirm the
    `id -u` guard clause exists and comes before any destructive
    command in the script's own source."""
    script = _read_script()
    guard_index = script.index("id -u")
    first_destructive = min(
        i for i in (script.find('rm -f "$MARKER"'), script.find("nmcli connection delete")) if i != -1
    )
    assert guard_index < first_destructive


def test_logs_the_reset_to_the_system_journal():
    """A reset run by hand, by the button (device/button_listener.py),
    or later by a remote-trigger watcher (see docs/FUTURE_WORK.md item
    2), is otherwise invisible
    once its terminal closes. This must record the event with `logger`
    so `journalctl -t teton-factory-reset` can answer "was this device
    ever factory reset, and when", both at the start (so a reset that
    fails partway through is still recorded as attempted) and once it
    actually completes."""
    script = _read_script()
    assert 'LOG_TAG="teton-factory-reset"' in script
    assert script.count('logger -t "$LOG_TAG"') == 2


def test_logs_the_start_before_anything_destructive():
    script = _read_script()
    start_log_index = script.index('logger -t "$LOG_TAG" "Factory reset started')
    first_destructive = min(
        i for i in (script.find('rm -f "$MARKER"'), script.find("nmcli connection delete")) if i != -1
    )
    assert start_log_index < first_destructive


def test_logs_completion_after_the_reset_steps():
    script = _read_script()
    completion_log_index = script.index('logger -t "$LOG_TAG" "Factory reset completed')
    # rfind, not find: "nmcli connection delete" now appears twice (target
    # network, then setup AP), and it is the later one that must precede
    # the completion log.
    last_destructive = max(script.find('rm -f "$MARKER"'), script.rfind("nmcli connection delete"))
    assert completion_log_index > last_destructive
