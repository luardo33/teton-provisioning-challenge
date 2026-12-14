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


@pytest.fixture
def extracted_postinst(built_deb_path, tmp_path):
    """Extracts postinst from the real built package (dpkg-deb
    --control needs no root, unlike an actual install) so its
    auto-detection logic can be run directly against a throwaway env
    file and a fake nmcli on PATH, without touching the real
    /etc/teton-provisioning.env or needing a real Wi-Fi radio."""
    ctrl_dir = tmp_path / "ctrl"
    subprocess.run(["dpkg-deb", "--control", built_deb_path, str(ctrl_dir)], check=True)
    postinst = ctrl_dir / "postinst"
    assert postinst.is_file()
    return postinst


def _run_postinst(postinst_path, env_file, fake_devices, bin_dir):
    """fake_devices is a list of "DEVICE:TYPE" lines the fake nmcli
    should print, one per nmcli-reported device, e.g. ["wlo1:wifi",
    "eth0:ethernet"]. Built as one real `echo` per line rather than a
    single multi-line string, since printf/echo do not reliably expand
    an embedded literal "\\n" the same way across shells."""
    nmcli_path = bin_dir / "nmcli"
    echo_lines = "\n".join(f'echo "{line}"' for line in fake_devices)
    nmcli_path.write_text(f"#!/bin/sh\n{echo_lines}\n")
    nmcli_path.chmod(0o755)
    result = subprocess.run(
        ["sh", str(postinst_path)],
        env={**os.environ, "TETON_ENV_FILE": str(env_file), "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def _read_interface(env_file) -> str:
    for line in env_file.read_text().splitlines():
        if line.startswith("TETON_WIFI_INTERFACE="):
            return line.split("=", 1)[1]
    raise AssertionError("TETON_WIFI_INTERFACE not found in env file")


def _write_fake_systemctl(bin_dir, log_path):
    """A fake systemctl that reports a real, running systemd (so
    `is-system-running` succeeds, matching a real installed device) and
    logs every call it receives to log_path, so a test can assert
    `enable --now` actually ran. Without this, postinst finds the real
    /usr/bin/systemctl later on PATH, whose `is-system-running` fails
    in this sandbox (no real systemd running here), and silently falls
    back to printing manual instructions instead."""
    systemctl_path = bin_dir / "systemctl"
    systemctl_path.write_text(f'#!/bin/sh\necho "$@" >> "{log_path}"\nexit 0\n')
    systemctl_path.chmod(0o755)


def test_postinst_auto_detects_a_single_wifi_interface(extracted_postinst, tmp_path):
    """The common real-hardware case: exactly one Wi-Fi radio. Caught
    on real hardware that a facilities technician, the PDF's own
    "non-developer" persona, cannot be expected to run `nmcli device
    status` and hand-edit a config file themselves."""
    env_file = tmp_path / "teton-provisioning.env"
    env_file.write_text("TETON_WIFI_INTERFACE=wlan0\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    result = _run_postinst(extracted_postinst, env_file, ["wlo1:wifi", "eth0:ethernet"], bin_dir)

    assert _read_interface(env_file) == "wlo1"
    assert "Detected a single Wi-Fi interface (wlo1)" in result.stdout


def test_postinst_leaves_the_placeholder_if_two_wifi_radios_are_found(extracted_postinst, tmp_path):
    """Two radios is genuinely ambiguous; guessing wrong would be worse
    than making the technician pick, so this must fall through to the
    manual instructions unchanged."""
    env_file = tmp_path / "teton-provisioning.env"
    env_file.write_text("TETON_WIFI_INTERFACE=wlan0\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    result = _run_postinst(extracted_postinst, env_file, ["wlan0:wifi", "wlan1:wifi"], bin_dir)

    assert _read_interface(env_file) == "wlan0"
    assert "Could not auto-detect a single Wi-Fi interface" in result.stdout


def test_postinst_leaves_the_placeholder_if_no_wifi_radio_is_found(extracted_postinst, tmp_path):
    env_file = tmp_path / "teton-provisioning.env"
    env_file.write_text("TETON_WIFI_INTERFACE=wlan0\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    result = _run_postinst(extracted_postinst, env_file, ["eth0:ethernet"], bin_dir)

    assert _read_interface(env_file) == "wlan0"
    assert "Could not auto-detect a single Wi-Fi interface" in result.stdout


def test_postinst_never_overwrites_an_already_customized_interface(extracted_postinst, tmp_path):
    """Guards against a second postinst run (e.g. on package upgrade)
    silently clobbering a value a technician already set by hand."""
    env_file = tmp_path / "teton-provisioning.env"
    env_file.write_text("TETON_WIFI_INTERFACE=wlp3s0\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    _run_postinst(extracted_postinst, env_file, ["wlo1:wifi"], bin_dir)

    assert _read_interface(env_file) == "wlp3s0"


def test_postinst_enables_the_button_watcher_under_real_systemd(extracted_postinst, tmp_path):
    """feature/button-instead-of-pin branch: teton-provisioning.service
    itself is deliberately NOT enabled/started here anymore (see
    docs/DEVELOPMENT_LOG.md for why this postinst used to do that).
    What gets enabled and started unconditionally now is the always-on
    button watcher instead, so a technician does not have to run that
    themselves either, matching the PDF's "usable by a non-developer"
    constraint the same way the interface auto-detection does."""
    env_file = tmp_path / "teton-provisioning.env"
    env_file.write_text("TETON_WIFI_INTERFACE=wlan0\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    systemctl_log = tmp_path / "systemctl_calls.log"
    _write_fake_systemctl(bin_dir, systemctl_log)

    result = _run_postinst(extracted_postinst, env_file, ["wlo1:wifi"], bin_dir)

    assert _read_interface(env_file) == "wlo1"
    calls = systemctl_log.read_text()
    assert "enable --now teton-button-watcher.service" in calls
    assert "enable --now teton-provisioning.service" not in calls
    assert "The button watcher is enabled and" in result.stdout
    assert "journalctl -u teton-provisioning.service -f" in result.stdout


def test_postinst_still_enables_the_button_watcher_even_with_an_ambiguous_interface(extracted_postinst, tmp_path):
    """The button watcher does not depend on TETON_WIFI_INTERFACE being
    right at all (it only matters for its own 6+s factory-reset action,
    not for starting); an ambiguous interface must not stop it from
    being enabled, or the button would not work on exactly the devices
    that most need a clear message telling the technician to fix the
    interface first."""
    env_file = tmp_path / "teton-provisioning.env"
    env_file.write_text("TETON_WIFI_INTERFACE=wlan0\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    systemctl_log = tmp_path / "systemctl_calls.log"
    _write_fake_systemctl(bin_dir, systemctl_log)

    result = _run_postinst(extracted_postinst, env_file, ["wlan0:wifi", "wlan1:wifi"], bin_dir)

    assert _read_interface(env_file) == "wlan0"
    calls = systemctl_log.read_text()
    assert "enable --now teton-button-watcher.service" in calls
    assert "Could not auto-detect a single Wi-Fi interface" in result.stdout


def test_postinst_does_not_start_the_button_watcher_without_real_systemd(extracted_postinst, tmp_path):
    """The existing sandbox/CI case: no fake systemctl at all, so
    postinst finds the real one later on PATH, whose
    is-system-running fails here. Must fall back to the manual
    instructions, never call enable --now blindly."""
    env_file = tmp_path / "teton-provisioning.env"
    env_file.write_text("TETON_WIFI_INTERFACE=wlan0\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    result = _run_postinst(extracted_postinst, env_file, ["wlo1:wifi"], bin_dir)

    assert "installed." in result.stdout
    assert "sudo systemctl enable --now teton-button-watcher.service" in result.stdout


def test_built_package_contains_the_expected_files(built_deb_path):
    result = subprocess.run(
        ["dpkg-deb", "--contents", built_deb_path], capture_output=True, text=True, check=True
    )
    listing = result.stdout
    assert f".{INSTALL_PATH}/device/app.py" in listing
    assert "./lib/systemd/system/teton-provisioning.service" in listing
    # feature/button-instead-of-pin branch: packaged alongside the
    # provisioning service's own unit, see that file's own comments for
    # why it has to be a separate unit.
    assert "./lib/systemd/system/teton-button-watcher.service" in listing
    assert f".{INSTALL_PATH}/device/button_listener.py" in listing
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
