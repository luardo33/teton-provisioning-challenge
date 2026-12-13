"""
network_manager.py

Wraps the two network operations the device needs, both done through
NetworkManager's CLI (nmcli), which is the standard way to manage Wi-Fi on
Ubuntu without hand-rolling wpa_supplicant config files:

  1. Bring up a temporary software access point (AP mode) on the device's
     Wi-Fi radio, so the configurator can join it and deliver credentials.
  2. Tear down the AP and join the real target network as a client
     (station mode), using the credentials just received.

A --simulate mode is included so the protocol logic (crypto, HTTP, state
machine) can be developed and tested on any machine, including one with no
Wi-Fi radio at all (e.g. this cloud sandbox). In simulate mode, no real
`nmcli` calls are made; instead the class logs what it *would* do and
returns a fabricated success/failure so the rest of the pipeline can be
exercised end to end. Real hardware runs must use --simulate false
(the default), which requires:
  - Ubuntu with NetworkManager installed and running
  - A Wi-Fi adapter whose driver supports AP (master) mode, exclusively
    available to this machine/VM (see README for passthrough notes)
  - Root privileges (nmcli needs them for most of these operations)
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("teton.network_manager")

AP_CONNECTION_NAME = "teton-provisioning-ap"
TARGET_CONNECTION_NAME = "teton-target-network"

# NetworkManager's "shared" hotspot mode (used by `nmcli device wifi
# hotspot`, see start_access_point) runs its own dnsmasq instance for
# the AP, and that instance reads every *.conf file in this directory
# each time it starts. Dropping a wildcard "address=/#/<ip>" record
# here is what makes every DNS lookup on the setup AP resolve to the
# device itself, which is what a phone's OS-level captive-portal probe
# needs in order to reach captive_portal.py at all (it always looks up
# a hostname, never an IP). A module-level constant, not hardcoded
# inline, so tests can point it at a throwaway directory instead of the
# real system path.
DNSMASQ_HIJACK_DIR = "/etc/NetworkManager/dnsmasq-shared.d"
DNSMASQ_HIJACK_FILE = "90-teton-captive-portal.conf"

# Same conf-dir, a different dnsmasq setting: dhcp-lease-max caps how many
# DHCP leases this dnsmasq instance will ever hand out at once. Setting it
# to 1 means at most one device can hold a usable IP address on the setup
# AP at any moment. A second phone can still associate to the Wi-Fi radio
# itself (dnsmasq does not control that, hostapd/wpa_supplicant does), but
# without a lease it has no IP in the AP's subnet and no route to this
# device's HTTP server, so it cannot reach /api/pair or /api/provision at
# all. This is enforcement at the DHCP layer, not the application layer:
# it closes the "which of two connected phones does a physical-button
# confirmation apply to" ambiguity by making sure there is never more
# than one actual candidate. See docs/ARCHITECTURE.md for why this is a
# different, complementary fix to the PIN, not a replacement for it.
DHCP_SINGLE_CLIENT_FILE = "10-teton-single-client.conf"

# NetworkManager's "shared" connection mode has used this exact gateway
# address as its deterministic default for its autoconfigured subnet for a
# long time, as long as that address is not already in use elsewhere on the
# system, which is true for a dedicated provisioning device with no other
# shared connections. It is only ever used as a guess to pre-stage the
# hijack file before the AP (and its dnsmasq) exist, so the common case
# needs no restart at all. The actual gateway IP is always re-read from
# NetworkManager afterwards and never trusted blindly; this file already
# got burned once assuming a fixed address (192.168.4.1, see start()).
DEFAULT_SHARED_AP_GATEWAY = "10.42.0.1"


class NetworkOperationError(RuntimeError):
    pass


def _redact_for_log(args: list[str]) -> list[str]:
    """Return a copy of an nmcli argument list with any value following a
    literal "password" token replaced. nmcli takes the Wi-Fi password as
    a plain positional argument, which otherwise ends up verbatim in the
    log line below, including the real target-network password on real
    hardware, not just in simulate mode."""
    redacted = list(args)
    for i, token in enumerate(redacted):
        if token == "password" and i + 1 < len(redacted):
            redacted[i + 1] = "***"
    return redacted


@dataclass
class ApConfig:
    interface: str
    ssid: str
    passphrase: str
    band: str = "bg"  # 2.4GHz is the safest default for widest device support


class NetworkManager:
    """Thin wrapper over nmcli, with a simulate mode for hardware-free testing."""

    def __init__(self, simulate: bool = False):
        self.simulate = simulate

    # -- low level -----------------------------------------------------

    def _run(self, args: list[str], best_effort: bool = False) -> subprocess.CompletedProcess:
        """best_effort=True marks a call whose own caller never treats a
        non-zero exit as a real failure, such as an idempotent "delete
        this profile if it exists" cleanup, where nmcli's "unknown
        connection" just means there was nothing to clean up. Logging
        that at ERROR unconditionally meant every single AP start, on
        the very first run or any run after a clean teardown, printed a
        scary-looking error line for a condition that was never actually
        a problem. Such a call is still logged, just at DEBUG, so the
        detail is there for anyone actually debugging nmcli behavior,
        without reading as something broken on every normal run.
        """
        logger.debug("nmcli %s", " ".join(_redact_for_log(args)))
        if self.simulate:
            logger.info("[SIMULATE] would run: nmcli %s", " ".join(_redact_for_log(args)))
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        result = subprocess.run(
            ["nmcli", *args],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            if best_effort:
                logger.debug(
                    "nmcli %s (non-zero, expected if there was nothing to do): %s",
                    " ".join(_redact_for_log(args)),
                    result.stderr.strip(),
                )
            else:
                logger.error("nmcli failed: %s", result.stderr.strip())
        return result

    # -- AP mode ---------------------------------------------------------

    def start_access_point(self, config: ApConfig) -> None:
        """Bring up a temporary Wi-Fi AP on the given interface."""
        logger.info(
            "Starting temporary AP ssid=%s on interface=%s",
            config.ssid,
            config.interface,
        )
        # Remove any stale profile with the same name first (idempotency).
        # Expected to fail with "unknown connection" whenever there is
        # nothing stale to remove, which is the common case.
        self._run(["connection", "delete", AP_CONNECTION_NAME], best_effort=True)

        result = self._run(
            [
                "device",
                "wifi",
                "hotspot",
                "ifname",
                config.interface,
                "con-name",
                AP_CONNECTION_NAME,
                "ssid",
                config.ssid,
                "password",
                config.passphrase,
            ]
        )
        if not self.simulate and result.returncode != 0:
            raise NetworkOperationError(f"Failed to start AP: {result.stderr}")

    def stop_access_point(self) -> None:
        logger.info("Stopping temporary AP")
        # Neither call's return code is checked: this is also best-effort
        # cleanup, and "unknown connection" here just means the AP was
        # already down or never started.
        self._run(["connection", "down", AP_CONNECTION_NAME], best_effort=True)
        self._run(["connection", "delete", AP_CONNECTION_NAME], best_effort=True)

    # -- captive-portal DNS hijack -----------------------------------------
    #
    # Best effort on both sides: if any step here fails (no root, the
    # distro lays out NetworkManager's config differently, dnsmasq is not
    # what is actually running), this only means a phone never gets the
    # automatic pop-up and has to open a browser by hand, exactly like
    # before this feature existed. It must never raise and block or break
    # the core provisioning flow, which has to keep working regardless.
    #
    # A SIGHUP to dnsmasq, which is the commonly documented way to make it
    # re-read --conf-dir snippets without dropping its DHCP leases, was
    # tried first and measured on a real Ubuntu 26.04 LTS laptop: the
    # signal had no effect at all, confirmed with repeated `dig` queries
    # against the AP's own dnsmasq both before and after a manual SIGHUP.
    # A freshly spawned dnsmasq, with the same file already on disk,
    # picked it up immediately. So the only confirmed-working way to make
    # an already-running AP apply a hijack file is to bounce the whole
    # connection and let NetworkManager respawn dnsmasq from scratch.

    def prestage_captive_dns(self, guessed_ip: str = DEFAULT_SHARED_AP_GATEWAY) -> None:
        """Write the hijack file before start_access_point() is even
        called, so the very first dnsmasq NetworkManager spawns for this
        AP already has it and enable_captive_dns below needs no restart
        at all in the common case where guessed_ip turns out right.
        Deliberately does not restart anything itself: there is nothing
        running yet to restart."""
        if self.simulate:
            return
        try:
            os.makedirs(DNSMASQ_HIJACK_DIR, exist_ok=True)
            path = os.path.join(DNSMASQ_HIJACK_DIR, DNSMASQ_HIJACK_FILE)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"address=/#/{guessed_ip}\n")
        except OSError as exc:
            logger.warning("Could not pre-stage captive-portal DNS hijack: %s", exc)

    def limit_ap_to_single_client(self) -> None:
        """Writes a dnsmasq conf-dir snippet capping this AP's DHCP server
        to one active lease (dhcp-lease-max=1), so only one device can
        ever hold a usable IP on the setup AP at a time.

        Must be called before start_access_point(), for the same reason
        prestage_captive_dns() must be: dnsmasq only reads *.conf files in
        DNSMASQ_HIJACK_DIR when it starts, not on SIGHUP (see
        enable_captive_dns's docstring for the measured proof of that).
        Unlike the captive-DNS hijack, this value never depends on
        anything discovered at runtime (it is always 1, by policy, not a
        guess), so there is no equivalent of enable_captive_dns needed
        here: nothing to compare against, nothing to conditionally
        restart for. It is simply written once, ahead of time.
        """
        if self.simulate:
            return
        try:
            os.makedirs(DNSMASQ_HIJACK_DIR, exist_ok=True)
            path = os.path.join(DNSMASQ_HIJACK_DIR, DHCP_SINGLE_CLIENT_FILE)
            with open(path, "w", encoding="utf-8") as f:
                f.write("dhcp-lease-max=1\n")
        except OSError as exc:
            logger.warning("Could not write single-client DHCP limit: %s", exc)

    def remove_single_client_limit(self) -> None:
        """Mirrors disable_captive_dns(): only ever called right after
        stop_access_point() has already torn down the AP connection and
        its dnsmasq along with it, so there is nothing left to restart,
        just a stale file to clean up before the next AP start."""
        if self.simulate:
            return
        try:
            path = os.path.join(DNSMASQ_HIJACK_DIR, DHCP_SINGLE_CLIENT_FILE)
            if os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            logger.warning("Could not remove single-client DHCP limit file: %s", exc)

    def enable_captive_dns(self, ap_ip: str) -> None:
        """Ensures the hijack file matches the AP's real ap_ip, which is
        only known once the AP is actually up. If prestage_captive_dns
        already wrote this exact address, the running dnsmasq already has
        it loaded correctly and nothing further needs to happen. Only
        when the file is missing or wrong (no prestage call was made, or
        NetworkManager picked a gateway other than the guessed default)
        does this write the correct file and pay for a restart."""
        if self.simulate:
            logger.info("[SIMULATE] would redirect all DNS lookups on the AP to %s", ap_ip)
            return
        path = os.path.join(DNSMASQ_HIJACK_DIR, DNSMASQ_HIJACK_FILE)
        wanted_contents = f"address=/#/{ap_ip}\n"
        try:
            try:
                with open(path, encoding="utf-8") as f:
                    already_correct = f.read() == wanted_contents
            except FileNotFoundError:
                already_correct = False
            if already_correct:
                logger.info(
                    "Captive-portal DNS hijack already correct for %s, no restart needed", ap_ip
                )
                return
            os.makedirs(DNSMASQ_HIJACK_DIR, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(wanted_contents)
            self._restart_dnsmasq()
            logger.info("Captive-portal DNS hijack enabled: all AP lookups resolve to %s", ap_ip)
        except OSError as exc:
            logger.warning("Could not enable captive-portal DNS hijack: %s", exc)

    def disable_captive_dns(self) -> None:
        """Only ever called right after stop_access_point(), which has
        already deleted the AP connection and its dnsmasq along with it
        (see provisioning_session.py). There is nothing left to restart
        here, so this just removes the now-stale hijack file so it is not
        sitting there the next time an AP starts."""
        if self.simulate:
            return
        try:
            path = os.path.join(DNSMASQ_HIJACK_DIR, DNSMASQ_HIJACK_FILE)
            if os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            logger.warning("Could not remove captive-portal DNS hijack file: %s", exc)

    def _restart_dnsmasq(self) -> None:
        # Bounce the AP connection so NetworkManager tears down and
        # respawns its shared-mode dnsmasq helper, which reads every
        # *.conf file in DNSMASQ_HIJACK_DIR again as part of starting up.
        # This briefly drops the AP; enable_captive_dns is only ever
        # called right after the AP first comes up, before a phone has
        # had any chance to join it yet.
        self._run(["connection", "down", AP_CONNECTION_NAME])
        self._run(["connection", "up", AP_CONNECTION_NAME])

    # -- joining the real network -----------------------------------------

    def connect_to_network(
        self,
        interface: str,
        ssid: str,
        password: str,
        timeout_s: float = 25.0,
        scan_timeout_s: float = 15.0,
    ) -> bool:
        """Join the target Wi-Fi network as a client using the given credentials.

        Returns True if NetworkManager reports the connection as active
        within timeout_s, False otherwise. Credentials are passed to nmcli
        as process arguments, never written to a world-readable file, and
        never logged.

        The radio was just running in AP mode (start_access_point /
        stop_access_point). NetworkManager's scan cache is stale right
        after that switch, so an immediate "device wifi connect" can fail
        with "no network with SSID found" even though the target network
        is reachable and the credentials are correct. Rather than guessing
        a fixed number of retries, this waits for the condition that
        actually matters: the target SSID showing up in a fresh scan,
        bounded by scan_timeout_s, before attempting to join at all.
        """
        logger.info("Joining target network on interface=%s", interface)
        # Same idempotent cleanup as start_access_point(): expected to
        # fail with "unknown connection" whenever there is no stale
        # profile from an earlier attempt to remove.
        self._run(["connection", "delete", TARGET_CONNECTION_NAME], best_effort=True)

        if not self.simulate:
            if not self._wait_for_ssid(interface, ssid, scan_timeout_s):
                logger.error(
                    "Gave up waiting for ssid to appear in scan results after %.0fs",
                    scan_timeout_s,
                )
                return False

        result = self._run(
            [
                "device",
                "wifi",
                "connect",
                ssid,
                "password",
                password,
                "ifname",
                interface,
                "name",
                TARGET_CONNECTION_NAME,
            ]
        )

        if self.simulate:
            # Simulated "real" network join always succeeds so the rest of
            # the pipeline (status reporting back to the configurator) can
            # be exercised in tests.
            time.sleep(0.2)
            return True

        if result.returncode != 0:
            logger.error("Failed to join target network: %s", result.stderr.strip())
            return False

        return self._wait_for_active(timeout_s)

    def _wait_for_ssid(
        self, interface: str, ssid: str, scan_timeout_s: float, poll_interval_s: float = 1.5
    ) -> bool:
        """Rescan until the given ssid shows up, or scan_timeout_s runs out.

        Right after stop_access_point(), the radio's scan list still
        reflects AP mode. A rescan request can also be rejected with
        "too soon" if one just ran on this interface; that is not fatal,
        it just means the next poll below will pick up whatever the
        radio already found in the meantime.
        """
        deadline = time.time() + scan_timeout_s
        self._run(["device", "wifi", "rescan", "ifname", interface])
        while time.time() < deadline:
            result = self._run(["-t", "-f", "SSID", "device", "wifi", "list", "ifname", interface])
            seen = {line.strip() for line in result.stdout.splitlines() if line.strip()}
            if ssid in seen:
                return True
            time.sleep(poll_interval_s)
            self._run(["device", "wifi", "rescan", "ifname", interface])
        return False

    def _wait_for_active(self, timeout_s: float) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            result = self._run(["-t", "-f", "GENERAL.STATE", "connection", "show", TARGET_CONNECTION_NAME])
            if "activated" in result.stdout.lower():
                return True
            time.sleep(1.0)
        return False

    def current_ip_address(self, interface: str) -> Optional[str]:
        if self.simulate:
            return "192.0.2.42"  # TEST-NET-1, obviously fake, for simulated runs
        result = self._run(["-t", "-f", "IP4.ADDRESS", "device", "show", interface])
        line = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
        # Format is typically "IP4.ADDRESS[1]:192.168.1.23/24"
        if ":" in line:
            addr = line.split(":", 1)[1]
            return addr.split("/")[0]
        return None
