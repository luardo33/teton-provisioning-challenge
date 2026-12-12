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

    def _run(self, args: list[str]) -> subprocess.CompletedProcess:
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
        self._run(["connection", "delete", AP_CONNECTION_NAME])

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
        self._run(["connection", "down", AP_CONNECTION_NAME])
        self._run(["connection", "delete", AP_CONNECTION_NAME])

    # -- captive-portal DNS hijack -----------------------------------------
    #
    # Best effort on both sides: if any step here fails (no root, the
    # distro lays out NetworkManager's config differently, dnsmasq is not
    # what is actually running), this only means a phone never gets the
    # automatic pop-up and has to open a browser by hand, exactly like
    # before this feature existed. It must never raise and block or break
    # the core provisioning flow, which has to keep working regardless.

    def enable_captive_dns(self, ap_ip: str) -> None:
        if self.simulate:
            logger.info("[SIMULATE] would redirect all DNS lookups on the AP to %s", ap_ip)
            return
        try:
            os.makedirs(DNSMASQ_HIJACK_DIR, exist_ok=True)
            path = os.path.join(DNSMASQ_HIJACK_DIR, DNSMASQ_HIJACK_FILE)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"address=/#/{ap_ip}\n")
            self._reload_dnsmasq()
            logger.info("Captive-portal DNS hijack enabled: all AP lookups resolve to %s", ap_ip)
        except OSError as exc:
            logger.warning("Could not enable captive-portal DNS hijack: %s", exc)

    def disable_captive_dns(self) -> None:
        if self.simulate:
            return
        try:
            path = os.path.join(DNSMASQ_HIJACK_DIR, DNSMASQ_HIJACK_FILE)
            if os.path.exists(path):
                os.remove(path)
                self._reload_dnsmasq()
        except OSError as exc:
            logger.warning("Could not remove captive-portal DNS hijack file: %s", exc)

    def _reload_dnsmasq(self) -> None:
        # SIGHUP makes dnsmasq re-read its config, including conf-dir
        # snippets, without dropping the AP it is already serving DHCP
        # leases for. Not routed through _run()/nmcli: this is a signal
        # to a process, not an nmcli operation.
        subprocess.run(["pkill", "-HUP", "-f", "dnsmasq"], capture_output=True, text=True, check=False)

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
        self._run(["connection", "delete", TARGET_CONNECTION_NAME])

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
