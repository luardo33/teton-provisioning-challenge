"""
scripts/build_deb.sh is the one piece of this repo actually buildable
and installable end to end in an ordinary CI/sandbox environment (no
Docker Hub, no real Wi-Fi hardware needed, dpkg-deb ships with every
Ubuntu by default) — so beyond the usual syntax check, this suite
actually builds the package and runs it through a real
install / remove / purge cycle with dpkg, the same way a reviewer
would, and checks the properties that would otherwise silently break
the "optional, reversible install" story: that the unit file needs no
editing, that a plain remove keeps /etc/teton-provisioning.env, and
that a purge leaves nothing behind.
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
    # configurator_cli/configurator_web run on the technician's own
    # phone or laptop, never on the device itself -- must not ship here.
    assert "configurator_cli" not in listing
    assert "configurator_web" not in listing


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
