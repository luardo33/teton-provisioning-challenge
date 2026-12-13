"""
scripts/build_deb.sh is buildable and installable end to end in an
ordinary CI/sandbox environment, with no real Wi-Fi hardware needed,
since dpkg-deb ships with every Ubuntu by default — so beyond the usual
syntax check, this suite actually builds the package and runs it
through a real install / remove / purge cycle with dpkg, the same way a
reviewer would, and checks the properties that would otherwise silently
break the "optional, reversible install" story: that the unit file
needs no editing, that a plain remove keeps
/etc/teton-provisioning.env, and that a purge leaves nothing behind.
"""

import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))
import provisioning_session  # noqa: E402

ROOT_DIR = os.path.join(os.path.dirname(__file__), "..")
SCRIPT_PATH = os.path.join(ROOT_DIR, "scripts", "build_deb.sh")
UNIT_PATH = os.path.join(ROOT_DIR, "systemd", "teton-provisioning.service")

PKG_NAME = "teton-provisioning"
INSTALL_PATH = "/opt/teton-provisioning-challenge"


def _read_script() -> str:
    with open(SCRIPT_PATH, encoding="utf-8") as f:
        return f.read()


def _read_unit() -> str:
    with open(UNIT_PATH, encoding="utf-8") as f:
        return f.read()


def test_script_exists_and_is_executable():
    assert os.path.isfile(SCRIPT_PATH)
    assert os.access(SCRIPT_PATH, os.X_OK)


def test_script_syntax_is_valid():
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash not available on this machine")
    result = subprocess.run([bash, "-n", SCRIPT_PATH], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_install_path_matches_the_units_own_placeholder():
    """If these ever drift apart, the packaged unit file would need
    editing after all, defeating the point of shipping it unchanged."""
    script = _read_script()
    unit = _read_unit()
    assert f'INSTALL_PATH="{INSTALL_PATH}"' in script
    assert f"WorkingDirectory={INSTALL_PATH}/device" in unit
    assert f"ExecStart=/usr/bin/python3 {INSTALL_PATH}/device/app.py" in unit


def test_marker_cleanup_on_purge_matches_the_real_default():
    """postrm's purge step hardcodes the marker directory to remove;
    this must stay the actual shipped default, the same one
    tests/test_systemd_unit.py and tests/test_factory_reset_script.py
    already cross-check."""
    script = _read_script()
    marker_dir = os.path.dirname(provisioning_session.DEFAULT_PROVISIONED_MARKER_PATH)
    assert f"rm -rf {marker_dir}" in script


@pytest.fixture(scope="module")
def built_deb_path():
    """Actually builds the .deb once for the whole module, the same
    command a reviewer would run, so the install/remove/purge tests
    below exercise the real artifact, not a description of it."""
    if not shutil.which("dpkg-deb"):
        pytest.skip("dpkg-deb not available on this machine")
    bash = shutil.which("bash")
    result = subprocess.run([bash, SCRIPT_PATH], cwd=ROOT_DIR, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    deb_path = os.path.join(ROOT_DIR, f"{PKG_NAME}_1.0.0_all.deb")
    assert os.path.isfile(deb_path)
    yield deb_path
    if os.path.exists(deb_path):
        os.remove(deb_path)


def test_built_package_contains_the_expected_files(built_deb_path):
    result = subprocess.run(
        ["dpkg-deb", "--contents", built_deb_path], capture_output=True, text=True, check=True
    )
    listing = result.stdout
    assert f".{INSTALL_PATH}/device/app.py" in listing
    assert "./lib/systemd/system/teton-provisioning.service" in listing
    assert "./etc/teton-provisioning.env" in listing
    # configurator_web/static IS device/app.py's own STATIC_DIR (a
    # sibling of device/, see app.py): this must ship, or GET / 404s on
    # every real install. Regression test for exactly that bug, see
    # test_a_packaged_install_can_actually_serve_its_own_pages below for
    # why a file-listing check alone was not enough to have caught it.
    assert f".{INSTALL_PATH}/configurator_web/static/index.html" in listing
    assert f".{INSTALL_PATH}/docs/CONFIGURATION_GUIDE.md" in listing
    assert f".{INSTALL_PATH}/docs/images/01-setup-complete.jpg" in listing
    # configurator_cli runs on a technician's own second laptop, never
    # on the device itself -- must not ship here.
    assert "configurator_cli" not in listing


def test_a_packaged_install_can_actually_serve_its_own_pages(built_deb_path, tmp_path, monkeypatch):
    """The file-listing check above would have passed even with
    configurator_web/static entirely missing from the package, as it
    in fact was until this test was added: a listing only proves a
    path string appears in `dpkg-deb --contents`' output, never that
    app.py's own STATIC_DIR computation (relative to its own installed
    __file__) actually resolves to a real file on disk. This test
    extracts the real built package (no root needed, unlike an actual
    apt-get install) and drives the real extracted app.py module
    through Flask's test client, so it fails the same way a real
    installed device would have."""
    extract_dir = tmp_path / "extracted"
    subprocess.run(["dpkg-deb", "--extract", built_deb_path, str(extract_dir)], check=True)

    installed_device_dir = extract_dir / INSTALL_PATH.lstrip("/") / "device"
    assert installed_device_dir.is_file() is False and installed_device_dir.is_dir()

    monkeypatch.syspath_prepend(str(installed_device_dir))
    monkeypatch.setenv("TETON_SIMULATE", "1")
    monkeypatch.setenv("TETON_CAPTIVE_PORT", "0")
    # Reimport fresh rather than reuse any already-imported `app`/
    # `guide_render` module from earlier in this test run: both compute
    # their paths from `__file__` at import time, so an already-cached
    # import from the dev checkout would silently pass this test
    # against the wrong files.
    for name in ("app", "guide_render", "provisioning_session", "captive_portal", "qr_display"):
        sys.modules.pop(name, None)
    import app as installed_app

    installed_app.app.testing = True
    client = installed_app.app.test_client()

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert b"Teton Setup" in index_resp.data

    js_resp = client.get("/app.js")
    assert js_resp.status_code == 200

    help_resp = client.get("/help")
    assert help_resp.status_code == 200
    assert b"Teton Device: step-by-step configuration guide" in help_resp.data

    help_image_resp = client.get("/help/images/01-setup-complete.jpg")
    assert help_image_resp.status_code == 200


def test_control_file_declares_the_real_runtime_dependencies(built_deb_path):
    result = subprocess.run(
        ["dpkg-deb", "--field", built_deb_path, "Depends"], capture_output=True, text=True, check=True
    )
    depends = result.stdout
    for pkg in ("python3", "python3-flask", "python3-cryptography", "network-manager"):
        assert pkg in depends


@pytest.mark.skipif(os.geteuid() != 0, reason="installing a .deb needs root")
def test_install_remove_purge_cycle(built_deb_path):
    """The real, end-to-end behavior a reviewer would see. Skipped
    automatically when not running as root (e.g. a reviewer's own
    unprivileged pytest run) rather than failing the whole suite over
    a test that cannot do anything meaningful without root anyway."""
    env_path = "/etc/teton-provisioning.env"
    unit_target = "/lib/systemd/system/teton-provisioning.service"

    def _dpkg_installed() -> bool:
        return subprocess.run(["dpkg", "-l", PKG_NAME], capture_output=True).returncode == 0

    if _dpkg_installed():
        subprocess.run(["dpkg", "--purge", PKG_NAME], capture_output=True)

    install = subprocess.run(["apt-get", "install", "-y", built_deb_path], capture_output=True, text=True)
    assert install.returncode == 0, install.stdout + install.stderr
    assert os.path.isfile(env_path)
    assert os.path.isfile(unit_target)
    assert os.path.isdir(f"{INSTALL_PATH}/device")

    remove = subprocess.run(["apt-get", "remove", "-y", PKG_NAME], capture_output=True, text=True)
    assert remove.returncode == 0, remove.stdout + remove.stderr
    assert os.path.isfile(env_path), "a plain remove must keep the conffile"
    assert not os.path.isdir(f"{INSTALL_PATH}/device")

    # reinstall so there is something to purge
    subprocess.run(["apt-get", "install", "-y", built_deb_path], capture_output=True, text=True)
    purge = subprocess.run(["apt-get", "purge", "-y", PKG_NAME], capture_output=True, text=True)
    assert purge.returncode == 0, purge.stdout + purge.stderr
    assert not os.path.exists(env_path), "a purge must remove the conffile too"
    assert subprocess.run(["dpkg", "-l", PKG_NAME], capture_output=True).returncode != 0
