"""
provisioning_session.py

The state machine that ties crypto, networking and QR pairing together.
This is the part that is identical whether it is driven by the Flask app
(real HTTP server) or by the test harness (direct function calls), so the
protocol logic lives here and both the web server and the pytest suite
call into it the same way.

State machine:

    IDLE -> AP_UP -> WAITING_FOR_CREDENTIALS -> CONNECTING -> CONNECTED
                                              `-> FAILED

A real device must only run this flow when it actually needs
provisioning (first boot with no saved facility-network credentials, or
after a factory reset), not on every boot once it is already on the
network. On master (the PIN-based submission that ships), that is
enforced at the systemd level: see PROVISIONED_MARKER_PATH below and
systemd/teton-provisioning.service's boot-time condition. On the
feature/button-instead-of-pin branch, the service is always on to
watch the button, so there is no boot-time gate; the same marker is
instead checked per button press, by button_listener.py's
Orchestrator.open_ap().
"""

from __future__ import annotations

import enum
import logging
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

import crypto_utils as crypto
import qr_display
from network_manager import AP_CONNECTION_NAME, TARGET_CONNECTION_NAME, ApConfig, NetworkManager

logger = logging.getLogger("teton.session")

# Written once this device has actually joined a real network (see
# _connect_in_background's success branch). On master, its only
# consumer is systemd/teton-provisioning.service's boot-time
# condition, which skips starting the provisioning server on every
# later boot once a device is already on the network, and runs it
# again after scripts/factory_reset.sh removes this file. On the
# feature/button-instead-of-pin branch, button_listener.py's
# Orchestrator.open_ap() reads this same file directly, since that
# branch's service has no boot-time gate to rely on (see this
# module's own top docstring). The path is deliberately
# a fixed, literal value, not an env-var override like
# TETON_WIFI_INTERFACE: systemd's Condition= directives are evaluated
# before EnvironmentFile=/Environment= are applied to the service's own
# process, so a path here that could vary per machine would silently
# stop matching what the unit file checks.
#
# DEFAULT_PROVISIONED_MARKER_PATH is the actual shipped value: the one
# that must match the literal hardcoded path in
# systemd/teton-provisioning.service's ConditionPathExists= and in
# scripts/factory_reset.sh (see tests/test_systemd_unit.py and
# tests/test_factory_reset_script.py). It is never overridden, by an
# env var or by a test, so those consistency checks stay meaningful
# regardless of what any individual test or script run does with
# PROVISIONED_MARKER_PATH below.
#
# PROVISIONED_MARKER_PATH is the live, operational path the running
# code actually reads and writes. Every test gets it replaced with a
# throwaway tmp_path by an autouse fixture (tests/conftest.py), so the
# suite never touches the real filesystem path; TETON_PROVISIONED_MARKER
# lets a real run (demo.sh, a container) do the same outside pytest.
DEFAULT_PROVISIONED_MARKER_PATH = "/var/lib/teton-provisioning/provisioned"
PROVISIONED_MARKER_PATH = os.environ.get(
    "TETON_PROVISIONED_MARKER", DEFAULT_PROVISIONED_MARKER_PATH
)


class State(str, enum.Enum):
    IDLE = "idle"
    AP_UP = "ap_up"
    WAITING_FOR_CREDENTIALS = "waiting_for_credentials"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    FAILED = "failed"


def _generate_ap_password(length: int = 12) -> str:
    # Avoid visually ambiguous characters (0/O, 1/l/I) since a technician
    # may have to read this off a small screen.
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _validate_wifi_credentials(ssid: str, password: str) -> Optional[str]:
    """Checks the already-stripped, already-nonempty ssid/password
    against the real 802.11/WPA-PSK limits, returning an error message
    if either is out of bounds, or None if both are fine.

    This is the one place that matters: receive_credentials() below is
    the single path every real submission (the web app, a future
    alternate client, a hand-built test request) goes through, the same
    reasoning the existing whitespace-trim comment there already gives.

    - SSID: 802.11 allows at most 32 bytes. A control character (an
      actual newline included) is rejected outright, independent of
      what 802.11 technically allows in an SSID byte string: this
      device writes the value straight into a NetworkManager keyfile
      (an INI-style format with no escaping here), where a literal
      newline would end the "ssid=" line early and let the rest of the
      value be parsed as new keyfile directives. See
      network_manager._reject_control_characters, which enforces this
      same rule again at the point the file is written, as a second,
      independent guard.
    - Password: either exactly 64 hexadecimal characters (a raw PSK,
      the other credential format WPA-PSK defines), or an 8-63
      character passphrase. The passphrase-to-PSK derivation (PBKDF2)
      that WPA-PSK defines is specified over ASCII only, so a passphrase
      here must be printable ASCII (0x20-0x7E), which also rejects
      control characters, including a literal newline, the same
      reasoning as the SSID check above.
    """
    if len(ssid.encode("utf-8")) > 32:
        return "Wi-Fi network name is too long (802.11 allows at most 32 bytes)."
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in ssid):
        return "Wi-Fi network name contains a character that isn't allowed."

    is_raw_psk = len(password) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in password)
    if not is_raw_psk:
        if not (8 <= len(password) <= 63):
            return "Wi-Fi password must be 8-63 characters, or exactly 64 hex characters for a raw key."
        if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in password):
            return "Wi-Fi password contains a character that isn't allowed."
    return None


@dataclass
class ProvisioningSession:
    interface: str
    simulate: bool = True
    device_id: str = field(default_factory=lambda: f"teton-{uuid.uuid4().hex[:8]}")
    ap_port: int = 8443

    state: State = field(default=State.IDLE, init=False)
    _keypair: crypto.KeyPair = field(init=False)
    _ap_password: str = field(init=False)
    _ap_ssid: Optional[str] = field(default=None, init=False)
    _session_key: Optional[bytes] = field(default=None, init=False)
    _error: Optional[str] = field(default=None, init=False)
    _last_ip: Optional[str] = field(default=None, init=False)
    # Set once, only on an actual successful join (never on a failed
    # attempt, including one that will be retried). app.py's run() waits
    # on this from a background thread to know when it is safe to shut
    # the process down, since this is meant to run once per boot, not
    # keep serving forever after the job it exists for is already done.
    connected_event: threading.Event = field(default_factory=threading.Event, init=False)

    def __post_init__(self):
        self._keypair = crypto.KeyPair.generate()
        self._ap_password = _generate_ap_password()
        self._nm = NetworkManager(simulate=self.simulate)

    # -- lifecycle --------------------------------------------------------

    def start(self, ap_ip: str = "192.168.4.1") -> qr_display.PairingInfo:
        """Bring up the temporary AP and return the pairing info for the QR."""
        ap_ssid = f"Teton-Setup-{self.device_id.split('-')[-1]}"
        self._ap_ssid = ap_ssid
        # Written before the AP exists, so the very first dnsmasq
        # NetworkManager spawns for it already has the hijack loaded and
        # enable_captive_dns below does not need to restart anything in
        # the common case (see NetworkManager.prestage_captive_dns).
        self._nm.prestage_captive_dns()
        # Also written before the AP exists, same reason: only one device
        # may hold a lease on this AP at a time (see
        # NetworkManager.limit_ap_to_single_client).
        self._nm.limit_ap_to_single_client()
        # A previous run on this same interface may never have reached
        # _connect_in_background's own cleanup (a `kill -9` of a stuck
        # process being the real-hardware case this was found from), in
        # which case a lease from that dead session is still on disk and
        # would otherwise consume this fresh AP's only allowed slot
        # before the current technician's phone ever gets a chance. See
        # NetworkManager.clear_stale_dhcp_lease.
        self._nm.clear_stale_dhcp_lease(self.interface)
        self._nm.start_access_point(
            ApConfig(interface=self.interface, ssid=ap_ssid, passphrase=self._ap_password)
        )
        self.state = State.AP_UP

        # NetworkManager picks the hotspot's gateway IP itself (commonly
        # 10.42.0.1, not the 192.168.4.1 this used to assume blindly), so
        # ask it for the real address instead of trusting the default
        # argument. A couple of short retries cover the rare case where
        # the address has not settled the instant the AP comes up; the
        # ap_ip default is only a last-resort fallback if that query
        # keeps coming back empty.
        for _ in range(3):
            actual_ip = self._nm.current_ip_address(self.interface)
            if actual_ip:
                ap_ip = actual_ip
                break
            time.sleep(0.5)
        else:
            logger.warning("Could not read the AP's real IP, falling back to %s", ap_ip)

        self._nm.enable_captive_dns(ap_ip)

        pairing = qr_display.PairingInfo(
            device_id=self.device_id,
            ap_ssid=ap_ssid,
            ap_password=self._ap_password,
            server_url=f"https://{ap_ip}:{self.ap_port}",
            pubkey_b64=self._keypair.public_bytes_b64(),
            pubkey_fingerprint=self._keypair.fingerprint(),
        )
        self.state = State.WAITING_FOR_CREDENTIALS
        logger.info("Session %s ready, waiting for configurator", self.device_id)
        return pairing

    def close_ap(self) -> None:
        """Tears the setup AP down without ever having joined a target
        network: the same NetworkManager cleanup _connect_in_background
        does right before attempting a join (stop_access_point,
        disable_captive_dns, remove_single_client_limit), just without
        the join itself. Used when nobody ever submits credentials
        before the AP's open window runs out (see app.py's
        _exit_after_ap_window_expires, feature/button-instead-of-pin
        branch), so the device is not left broadcasting a joinable,
        password-protected network with nothing listening behind it.
        Every one of these NetworkManager calls is already
        best-effort, so this is safe to call even if start() was never
        called or the AP was already brought down some other way."""
        self._nm.stop_access_point()
        self._nm.disable_captive_dns()
        self._nm.remove_single_client_limit(self.interface)
        self.state = State.IDLE

    def pairing_response(self) -> dict:
        """What GET /pair returns: just our public key material, no secrets."""
        return {
            "device_id": self.device_id,
            "pubkey": self._keypair.public_bytes_b64(),
            "pubkey_fp": self._keypair.fingerprint(),
        }

    def receive_credentials(self, configurator_pubkey_b64: str, envelope: dict) -> dict:
        """Handle the POST /provision body.

        envelope is {"nonce": ..., "ciphertext": ...} produced by the
        configurator using the session key derived from
        (configurator_private_key, our_public_key).

        No PIN is checked here on this branch. master's PIN existed to
        prove the configurator had physical access to the device: GET
        /api/pair hands the device's public key to anyone on the setup
        AP, so knowing the key proves nothing about having seen the
        device, and the PIN, read off the device's own screen, closed
        that gap for a purely remote attacker. On this branch, the
        setup AP itself cannot exist in the first place without someone
        physically holding Orchestrator's button for 3-6s (see
        button_listener.py and docs/ARCHITECTURE.md section 3): nobody
        remote can ever reach this AP, let alone this endpoint, without
        a person at the device having opened it first. The PIN would be
        proving the same thing a second time, so it was removed rather
        than kept redundant. The fingerprint confirmation step (GET
        /api/pair, checked by the configurator before submitting
        anything) stays: it guards against a different thing, a rogue
        device impersonating the real one, which physical access to a
        button does nothing to rule out.

        This returns as soon as the credentials are decrypted, before
        touching the network at all. On real hardware, stopping this
        device's own AP happens as part of the network switch below, and
        that AP is what carries this very HTTP request: finishing the
        switch before answering means trying to send the response over a
        connection the device just tore down, which is exactly what used
        to leave the configurator's page stuck on "Sending credentials..."
        indefinitely. The actual AP teardown and target-network join now
        happen in a background thread, started below, and the
        configurator is expected to learn the outcome from GET
        /api/status instead (see app.js's pollStatus()), which tolerates
        losing its connection once the AP it was polling over goes away.

        Accepted from WAITING_FOR_CREDENTIALS (the normal first attempt)
        and also from FAILED: a failed join restarts this same AP (see
        _connect_in_background), so the technician can land back on this
        page and submit corrected credentials without restarting the
        whole process.
        """
        if self.state not in (State.WAITING_FOR_CREDENTIALS, State.FAILED):
            raise RuntimeError(f"Not expecting credentials in state {self.state}")

        self._error = None

        peer_pub: X25519PublicKey = crypto.public_key_from_b64(configurator_pubkey_b64)
        self._session_key = crypto.derive_session_key(self._keypair.private_key, peer_pub)

        try:
            payload = crypto.decrypt_payload(
                self._session_key, envelope, associated_data=self.device_id.encode()
            )
        except Exception as exc:  # noqa: BLE001 - we want to report any decrypt failure
            self.state = State.FAILED
            self._error = "Could not decrypt credentials. Check the pairing code and retry."
            logger.warning("Decryption failed: %s", exc)
            raise

        # Trimmed here, not just in the configurator's own UI: this is the
        # one place every submission path (the real web app, a future
        # alternate client, a hand-built request while testing) actually
        # goes through, so it is the only place this check can be trusted
        # to run. A trailing space typed or auto-inserted into the SSID or
        # password field would otherwise reach nmcli unmodified and fail
        # there with a confusing network-level error instead of this
        # clear one. Password is trimmed too: a stray edge space is a far
        # more likely cause of a join failure than a real WPA-PSK
        # passphrase that intentionally starts or ends with one.
        ssid = payload["ssid"].strip()
        password = payload["password"].strip()
        if not ssid or not password:
            self.state = State.FAILED
            self._error = "Network name and password can't be empty."
            logger.warning("Rejected a provisioning attempt with an empty ssid or password")
            raise ValueError(self._error)

        # Beyond "not empty": reject anything that does not fit what
        # 802.11/WPA-PSK actually allows, before this ever reaches
        # NetworkManager. See _validate_wifi_credentials for why, which
        # includes a real, security-relevant case: a value with an
        # embedded control character (an actual newline, not whitespace,
        # so .strip() above never touches it) would otherwise reach
        # network_manager._write_target_connection_profile's keyfile
        # write and could inject extra lines into that 0600 root-owned
        # connection profile.
        validation_error = _validate_wifi_credentials(ssid, password)
        if validation_error:
            self.state = State.FAILED
            self._error = validation_error
            logger.warning("Rejected a provisioning attempt: %s", validation_error)
            raise ValueError(self._error)
        logger.info("Credentials received for target ssid=%s", ssid)

        self.state = State.CONNECTING
        threading.Thread(
            target=self._connect_in_background, args=(ssid, password), daemon=True
        ).start()
        return {"status": "connecting"}

    def _connect_in_background(self, ssid: str, password: str) -> None:
        """Tears down the AP and joins the target network, off the request
        thread. The short delay first is a pragmatic gap, not a
        guarantee: it gives the "connecting" HTTP response above a
        moment to actually leave over the AP before this takes it down.
        Most Wi-Fi chips cannot run AP and client mode on the same radio
        at once, so there is no way to verify the target credentials
        before giving up this device's own AP; this is the same
        constraint balena's wifi-connect documents for the same reason.
        Their answer, used here too: don't try to verify beforehand,
        detect the failure after, and recover from it by bringing the
        AP back up for another attempt instead of leaving the technician
        stuck without even knowing why.
        """
        if not self.simulate:
            time.sleep(0.5)

        self._nm.stop_access_point()
        self._nm.disable_captive_dns()
        self._nm.remove_single_client_limit(self.interface)
        success = self._nm.connect_to_network(self.interface, ssid, password)

        if success:
            self.state = State.CONNECTED
            self._last_ip = self._nm.current_ip_address(self.interface)
            logger.info("Connected to target network, ip=%s", self._last_ip)
            self._mark_provisioned()
            self.connected_event.set()
        else:
            # Deliberately generic: this message lands in self._error,
            # which GET /api/status reports to anyone who can reach that
            # endpoint. Naming the real ssid here, as this message used
            # to, would leak the facility's Wi-Fi network name. The
            # generic wording also avoids telling an attacker which
            # specific field (ssid or password) was wrong, though the
            # per-IP rate limit already makes brute-forcing either one
            # impractical on its own; see docs/ARCHITECTURE.md's
            # trust-model section.
            self._error = "Could not connect with the details provided. Check the network name and password, then try again."
            logger.error("Failed to join target ssid=%s", ssid)
            logger.info("Restarting setup AP %s so the technician can retry", self._ap_ssid)
            self._nm.prestage_captive_dns()
            self._nm.limit_ap_to_single_client()
            # Normally already a no-op here: remove_single_client_limit()
            # a few lines above already cleared this. Kept for the same
            # reason start() now calls it too, symmetry with every other
            # path that brings this AP up, not because a failed join is
            # known to leave a new lease behind.
            self._nm.clear_stale_dhcp_lease(self.interface)
            self._nm.start_access_point(
                ApConfig(interface=self.interface, ssid=self._ap_ssid, passphrase=self._ap_password)
            )
            restart_ip = self._nm.current_ip_address(self.interface)
            if restart_ip:
                self._nm.enable_captive_dns(restart_ip)
            else:
                logger.warning("Could not read the restarted AP's IP, captive-portal DNS hijack skipped")
            # Only flip to FAILED once the AP is back up, so a status poll
            # that lands between the two never reports FAILED while the
            # technician's phone still has no way to reach this device.
            self.state = State.FAILED

    def _mark_provisioned(self) -> None:
        """Writes PROVISIONED_MARKER_PATH so a future boot of this same
        device skips straight past the provisioning flow (see that
        constant's own docstring). Never raises: a device that joined
        the real network successfully must not be treated as having
        failed just because this bookkeeping write hit a permissions or
        missing-directory problem, the same defensive stance as
        NetworkManager.enable_captive_dns."""
        try:
            marker_dir = os.path.dirname(PROVISIONED_MARKER_PATH)
            if marker_dir:
                os.makedirs(marker_dir, exist_ok=True)
            with open(PROVISIONED_MARKER_PATH, "w", encoding="utf-8") as f:
                f.write(f"{self.device_id}\n")
            logger.info("Wrote provisioned marker at %s", PROVISIONED_MARKER_PATH)
        except OSError as exc:
            logger.warning("Could not write provisioned marker at %s: %s", PROVISIONED_MARKER_PATH, exc)

    def factory_reset(self) -> None:
        """Puts an already-provisioned device back into setup mode:
        removes the provisioned marker and deletes both saved
        connection profiles (the facility network, and the setup AP
        itself in case a prior run was interrupted before anyone ever
        submitted credentials). The same three steps
        scripts/factory_reset.sh already performs from a shell prompt,
        reimplemented here, not shared with it, since that script runs
        standalone via sudo and this runs inside the same long-lived
        process as everything else in this class (see
        device/button_listener.py, the only other caller today). Kept
        deliberately small and duplicated rather than unifying the two,
        see docs/DEVELOPMENT_LOG.md.

        Does not bring the setup AP back up or restart anything itself;
        a caller that wants the device actually back in setup mode
        right now, not just on its next boot, has to do that
        separately (button_listener.py's factory-reset action calls
        "systemctl restart" after this, the in-process equivalent of
        the shell script's own last step)."""
        try:
            if os.path.exists(PROVISIONED_MARKER_PATH):
                os.remove(PROVISIONED_MARKER_PATH)
                logger.info("Factory reset: removed provisioned marker at %s", PROVISIONED_MARKER_PATH)
            else:
                logger.info("Factory reset: no provisioned marker at %s (already reset, or never provisioned)", PROVISIONED_MARKER_PATH)
        except OSError as exc:
            logger.warning("Factory reset: could not remove provisioned marker at %s: %s", PROVISIONED_MARKER_PATH, exc)
        self._nm.delete_connection(TARGET_CONNECTION_NAME)
        self._nm.delete_connection(AP_CONNECTION_NAME)
        logger.info("Factory reset: removed saved connection profiles, device is back in setup mode")

    def status(self) -> dict:
        return {
            "device_id": self.device_id,
            "state": self.state.value,
            "ip": self._last_ip,
            "error": self._error,
        }
