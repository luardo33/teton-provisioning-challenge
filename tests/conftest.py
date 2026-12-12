"""
Shared pytest fixtures for the whole tests/ directory.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import pytest  # noqa: E402
import provisioning_session  # noqa: E402


@pytest.fixture(autouse=True)
def _never_touch_the_real_provisioned_marker_path(tmp_path, monkeypatch):
    """A successful join writes PROVISIONED_MARKER_PATH
    (device/provisioning_session.py's _mark_provisioned). Without this,
    any test anywhere in the suite that exercises a successful connect
    — not just the tests written specifically for this feature — would
    write to the real default path (/var/lib/teton-provisioning/...) on
    whatever machine runs the suite: it needs permissions the test
    suite has no business requiring, and leaves real state behind
    between runs.

    Autouse so every test gets a safe, unique, throwaway path by
    default; a test that cares about the marker's exact value (or
    about write failures) overrides this with its own
    monkeypatch.setattr call, which simply layers on top for that one
    test.

    This does not affect provisioning_session.DEFAULT_PROVISIONED_MARKER_PATH,
    the separate, never-overridden constant that
    tests/test_systemd_unit.py and tests/test_factory_reset_script.py
    check against the literal paths hardcoded in the systemd unit and
    in scripts/factory_reset.sh.
    """
    monkeypatch.setattr(
        provisioning_session,
        "PROVISIONED_MARKER_PATH",
        str(tmp_path / "provisioned-marker-default"),
    )
