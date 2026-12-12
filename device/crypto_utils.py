"""
crypto_utils.py

Application-layer encryption for the provisioning payload.

Why this exists even though the local channel (temporary Wi-Fi AP) is
already WPA2-encrypted: WPA2 protects the link, but the AP passphrase is
shown in the clear on the device's screen / QR code so that a non-technical
technician can join it. Anyone who can see that passphrase (a photo of the
screen, someone standing nearby) can join the AP and would, without this
extra layer, be able to see the WiFi credentials in plaintext HTTP traffic.

So we add a second, independent layer:
    1. X25519 ECDH key exchange, authenticated out-of-band via the QR code
       (the device's public key fingerprint is printed in the QR; the
       configurator checks it matches before trusting the connection).
    2. HKDF-SHA256 to derive a symmetric session key from the shared secret.
    3. AES-256-GCM to encrypt the actual SSID/password payload.

This means even a full capture of the Wi-Fi traffic (or a rogue client who
guessed/leaked the AP passphrase) still cannot read the target network's
real credentials without breaking X25519/AES-GCM.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

HKDF_INFO = b"teton-provisioning-v1"
NONCE_LEN = 12  # AES-GCM standard nonce size

# RFC 5869 says that when no salt is supplied, implementations must use a
# string of HashLen zero bytes instead, so leaving salt=None here already
# meant this. Spelling it out explicitly mirrors what app.js does on the
# browser side (it builds an actual all-zero Uint8Array(32) and passes
# it), so both sides now state the same value instead of one of them
# relying on a library default to land on it.
HKDF_SALT = b"\x00" * 32


@dataclass
class KeyPair:
    private_key: X25519PrivateKey
    public_key: X25519PublicKey

    @classmethod
    def generate(cls) -> "KeyPair":
        priv = X25519PrivateKey.generate()
        return cls(private_key=priv, public_key=priv.public_key())

    def public_bytes_b64(self) -> str:
        raw = self.public_key.public_bytes_raw()
        return base64.urlsafe_b64encode(raw).decode("ascii")

    def fingerprint(self) -> str:
        """Short human-checkable fingerprint of the public key.

        Printed on the device's QR code / screen so the configurator app
        can confirm it is really talking to this device's advertised key,
        not a key injected by a man-in-the-middle on the temporary AP.
        """
        import hashlib

        raw = self.public_key.public_bytes_raw()
        digest = hashlib.sha256(raw).hexdigest()
        # Group into readable blocks, e.g. "A1B2-C3D4-E5F6-..."
        short = digest[:16].upper()
        return "-".join(short[i : i + 4] for i in range(0, len(short), 4))


def public_key_from_b64(data: str) -> X25519PublicKey:
    raw = base64.urlsafe_b64decode(data.encode("ascii"))
    return X25519PublicKey.from_public_bytes(raw)


def derive_session_key(private_key: X25519PrivateKey, peer_public_key: X25519PublicKey) -> bytes:
    shared_secret = private_key.exchange(peer_public_key)
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=HKDF_SALT,
        info=HKDF_INFO,
    )
    return hkdf.derive(shared_secret)


def encrypt_payload(session_key: bytes, plaintext_obj: dict, associated_data: bytes | None = None) -> dict:
    """Encrypt a JSON-serializable dict. Returns a dict safe to send as JSON.

    associated_data is authenticated but not encrypted: AES-GCM will
    refuse to decrypt if it does not match exactly on the receiving end.
    Passing the target device's device_id here ties an envelope to that
    one device, so it cannot be captured and replayed, even unmodified,
    against a different device that happens to be waiting for setup at
    the same time and sharing the same ephemeral session-key shape.
    """
    aesgcm = AESGCM(session_key)
    nonce = os.urandom(NONCE_LEN)
    plaintext = json.dumps(plaintext_obj).encode("utf-8")
    ciphertext = aesgcm.encrypt(nonce, plaintext, associated_data=associated_data)
    return {
        "nonce": base64.urlsafe_b64encode(nonce).decode("ascii"),
        "ciphertext": base64.urlsafe_b64encode(ciphertext).decode("ascii"),
    }


def decrypt_payload(session_key: bytes, envelope: dict, associated_data: bytes | None = None) -> dict:
    aesgcm = AESGCM(session_key)
    nonce = base64.urlsafe_b64decode(envelope["nonce"].encode("ascii"))
    ciphertext = base64.urlsafe_b64decode(envelope["ciphertext"].encode("ascii"))
    plaintext = aesgcm.decrypt(nonce, ciphertext, associated_data=associated_data)
    return json.loads(plaintext.decode("utf-8"))
