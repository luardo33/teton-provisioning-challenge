"""
scripts/demo.sh is exercised end to end informally every time someone
actually runs it (that is the point of the script), but nothing in the
automated suite caught two real bugs found on real hardware: the file
was missing its executable bit (same class of bug as
scripts/build_docs_pdf.py, see test_build_docs_pdf_script.py), and it
depends on curl, which scripts/setup.sh never installed. Same minimal
checks as test_setup_script.py and test_factory_reset_script.py use for
their own scripts, which have no pure logic to call into either.
"""

import os
import shutil
import subprocess

SCRIPT_PATH = os.path.join(os.path.dirname(__file__), "..", "scripts", "demo.sh")
SETUP_SCRIPT_PATH = os.path.join(os.path.dirname(__file__), "..", "scripts", "setup.sh")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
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


def test_every_external_command_demo_sh_calls_is_installed_by_setup_sh():
    # Caught on real hardware: demo.sh calls curl (to read the
    # simulate-mode debug PIN), but setup.sh's apt install line never
    # included it, so a freshly set-up machine could run setup.sh
    # successfully and still have demo.sh fail partway through with
    # "curl: command not found". node is covered the same way, since
    # demo.sh also drives scripts/node_configurator_sim.js through it.
    demo_script = _read(SCRIPT_PATH)
    setup_script = _read(SETUP_SCRIPT_PATH)
    if "curl " in demo_script or "curl\n" in demo_script or "curl)" in demo_script:
        assert "curl" in setup_script, (
            "demo.sh calls curl but scripts/setup.sh does not install it"
        )
    if " node " in demo_script:
        assert "nodejs" in setup_script, (
            "demo.sh calls node but scripts/setup.sh does not install nodejs"
        )
