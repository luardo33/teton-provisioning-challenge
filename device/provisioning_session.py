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

"""

from __future__ import annotations

import enum
import logging
import secrets
import string
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

import crypto_utils as crypto
import qr_display
from network_manager import ApConfig, NetworkManager

logger = logging.getLogger("teton.session")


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


@dataclass
class ProvisioningSession:
    interface: str
    simulate: bool = True
    device_id: str = field(default_factory=lambda: f"teton-{uuid.uuid4().hex[:8]}")
    ap_port: int = 8443

    state: State = field(default=State.IDLE, init=False)
    _keypair: crypto.KeyPair = field(init=False)
    _ap_password: str = field(init=False)
    _session_key: Optional[bytes] = field(default=None, init=False)
    _error: Optional[str] = field(default=None, init=False)
    _last_ip: Optional[str] = field(default=None, init=False)

    def __post_init__(self):
        self._keypair = crypto.KeyPair.generate()
        self._ap_password = _generate_ap_password()
        self._nm = NetworkManager(simulate=self.simulate)

    # -- lifecycle --------------------------------------------------------

    def start(self, ap_ip: str = "192.168.4.1") -> qr_display.PairingInfo:
        """Bring up the temporary AP and return the pairing info for the QR."""
        ap_ssid = f"Teton-Setup-{self.device_id.split('-')[-1]}"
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
        """
        if self.state != State.WAITING_FOR_CREDENTIALS:
            raise RuntimeError(f"Not expecting credentials in state {self.state}")

        peer_pub: X25519PublicKey = crypto.public_key_from_b64(configurator_pubkey_b64)
        self._session_key = crypto.derive_session_key(self._keypair.private_key, peer_pub)

        try:
            payload = crypto.decrypt_payload(self._session_key, envelope)
        except Exception as exc:  # noqa: BLE001 - we want to report any decrypt failure
            self.state = State.FAILED
            self._error = "Could not decrypt credentials. Check the pairing code and retry."
            logger.warning("Decryption failed: %s", exc)
            raise

        ssid = payload["ssid"]
        password = payload["password"]
        logger.info("Credentials received for target ssid=%s", ssid)

        self.state = State.CONNECTING
        self._nm.stop_access_point()
        success = self._nm.connect_to_network(self.interface, ssid, password)

        if success:
            self.state = State.CONNECTED
            self._last_ip = self._nm.current_ip_address(self.interface)
            logger.info("Connected to %s, ip=%s", ssid, self._last_ip)
            return {"status": "connected", "ip": self._last_ip}
        else:
            self.state = State.FAILED
            self._error = f"Could not join '{ssid}'. Check the password and try again."
            logger.error(self._error)
            return {"status": "failed", "error": self._error}

    def status(self) -> dict:
        return {
            "device_id": self.device_id,
            "state": self.state.value,
            "ip": self._last_ip,
            "error": self._error,
        }
