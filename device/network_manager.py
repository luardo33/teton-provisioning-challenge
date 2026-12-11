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
import subprocess
import time
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("teton.network_manager")

AP_CONNECTION_NAME = "teton-provisioning-ap"
TARGET_CONNECTION_NAME = "teton-target-network"


class NetworkOperationError(RuntimeError):
    pass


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
        logger.debug("nmcli %s", " ".join(args))
        if self.simulate:
            logger.info("[SIMULATE] would run: nmcli %s", " ".join(args))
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

    # -- joining the real network -----------------------------------------

    def connect_to_network(
        self, interface: str, ssid: str, password: str, timeout_s: float = 25.0
    ) -> bool:
        """Join the target Wi-Fi network as a client using the given credentials.

        Returns True if NetworkManager reports the connection as active
        within timeout_s, False otherwise. Credentials are passed to nmcli
        as process arguments, never written to a world-readable file, and
        never logged.
        """
        logger.info("Joining target network ssid=%s on interface=%s", ssid, interface)
        self._run(["connection", "delete", TARGET_CONNECTION_NAME])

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
            logger.error("Failed to join target network: %s", result.stderr)
            return False

        return self._wait_for_active(timeout_s)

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
