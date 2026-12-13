"""
test_form_validation_js.py

Shells out to tests/test_form_validation.js so the one pure JS function
this project has (canSubmit, in configurator_web/static/form_validation.js)
gets real automated coverage under the same `pytest -q` command as
everything else, rather than needing a separate step someone has to
remember to run.

This project has no Node-based test framework and no package.json; this
is a single plain Node script, see its own docstring for why. Node
itself is already a dependency of this project (scripts/setup.sh
installs it for scripts/node_configurator_sim.js, see README.md), so
this does not introduce a new toolchain, only one more small use of a
tool already required. The skip below is just defensive: if Node
happens to be missing from wherever this runs anyway, this one check
is skipped rather than failing the rest of the suite.
"""

import os
import shutil
import subprocess

import pytest

NODE = shutil.which("node")
SCRIPT_PATH = os.path.join(os.path.dirname(__file__), "test_form_validation.js")


@pytest.mark.skipif(
    NODE is None,
    reason="node is not installed; configurator_web/static/form_validation.js was not re-verified by this run",
)
def test_can_submit_logic_via_node():
    result = subprocess.run([NODE, SCRIPT_PATH], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert "all assertions passed" in result.stdout
