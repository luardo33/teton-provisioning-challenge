"""
test_form_validation_js.py

Shells out to tests/test_form_validation.js so the one pure JS function
this project has (canSubmit, in configurator_web/static/form_validation.js)
gets real automated coverage under the same `pytest -q` command as
everything else, rather than needing a separate step someone has to
remember to run.

This project has no Node-based test framework and no package.json; this
is a single plain Node script, see its own docstring for why. If Node
is not installed wherever this runs, that one check is skipped, not
failed: Node is not otherwise a dependency of this project, and a
missing *optional* tool should not take down the rest of the suite.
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
