"""
Shared pytest fixtures for the whole tests/ directory.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import pytest  # noqa: E402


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

    The import is deliberately inside this function, not at this
    file's own top level. tests/test_build_deb_script.py's packaged
    install test pops "provisioning_session" out of sys.modules to
    force a fresh reimport of the actually-installed copy, and that
    reimport replaces the module object for the rest of the suite's
    process. A module-level import here would capture a reference to
    the object that existed when conftest.py was first loaded, before
    any of that happens, and this fixture would go on patching that
    stale object while button_listener.py's own lazy imports (and
    anything else importing after the swap) resolve to the new one,
    silently stopping this fixture from protecting anything. Importing
    here instead re-resolves against whatever is currently live in
    sys.modules, every time, for every test.

    This does not affect provisioning_session.DEFAULT_PROVISIONED_MARKER_PATH,
    the separate, never-overridden constant that
    tests/test_systemd_unit.py and tests/test_factory_reset_script.py
    check against the literal paths hardcoded in the systemd unit and
    in scripts/factory_reset.sh.
    """
    import provisioning_session

    monkeypatch.setattr(
        provisioning_session,
        "PROVISIONED_MARKER_PATH",
        str(tmp_path / "provisioned-marker-default"),
    )
