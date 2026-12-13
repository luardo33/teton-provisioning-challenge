"""
scripts/setup.sh has no pure logic to call into either (it is a thin
wrapper around apt/pip, meaningless to actually run against a real
system from this test suite, same reasoning as test_factory_reset_script.py).
What is worth guarding here is syntax validity and that it has not
drifted from requirements.txt or from the package list the two
README.md "Setup" sections document.
"""

import os
import shutil
import subprocess
import sys

SCRIPT_PATH = os.path.join(os.path.dirname(__file__), "..", "scripts", "setup.sh")
REQUIREMENTS_PATH = os.path.join(os.path.dirname(__file__), "..", "requirements.txt")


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


def test_installs_every_apt_package_both_setup_paths_need():
    # network-manager (real hardware) and nodejs/npm (simulated demo,
    # which drives the browser-side crypto check through Node) both
    # need to be here, since this one script replaces both of
    # README.md's separate "Setup" sections. curl was missing here
    # until found on real hardware: scripts/demo.sh calls it to read
    # the simulate-mode debug PIN, and it is not guaranteed present on
    # a minimal/live Ubuntu image.
    script = _read_script()
    for package in ("python3", "python3-pip", "nodejs", "npm", "network-manager", "curl"):
        assert package in script, f"{package} missing from scripts/setup.sh"


def test_installs_from_requirements_txt_with_break_system_packages():
    script = _read_script()
    assert os.path.isfile(REQUIREMENTS_PATH)
    assert "pip install" in script
    assert "--break-system-packages" in script
    assert "requirements.txt" in script


def test_installs_python_packages_as_root_not_the_invoking_user():
    # device/app.py always runs as root (manually with sudo, or under
    # systemd), because nmcli and binding port 80 both need root. A
    # plain, non-sudo "pip install" here installs into the invoking
    # user's own ~/.local, which root's Python does not see, so
    # app.py would fail with ModuleNotFoundError the moment it is
    # actually run, even right after "pip install" reported success.
    # Caught on real hardware: a fresh Ubuntu live session ran this
    # script as the "ubuntu" user, then "sudo python3 app.py" failed
    # with ModuleNotFoundError: No module named 'flask'.
    script = _read_script()
    assert "sudo pip install" in script


def test_exits_on_first_failure():
    # set -e (as part of -euo pipefail) is what makes a failed apt
    # install stop the script instead of silently continuing to pip
    # install against missing system packages.
    script = _read_script()
    assert "set -euo pipefail" in script


def test_refuses_to_run_on_a_machine_without_apt_before_anything_else():
    # Without this, a non-Ubuntu/Debian machine would fail confusingly
    # partway through, on whichever apt command happens to come first,
    # rather than with a clear message up front.
    script = _read_script()
    guard_index = script.index("command -v apt")
    first_apt_call = script.index("sudo apt update")
    assert guard_index < first_apt_call
