import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import pytest
import crypto_utils as crypto


def test_ecdh_roundtrip_matches_on_both_sides():
    device = crypto.KeyPair.generate()
    configurator = crypto.KeyPair.generate()

    device_session_key = crypto.derive_session_key(
        device.private_key, crypto.public_key_from_b64(configurator.public_bytes_b64())
    )
    configurator_session_key = crypto.derive_session_key(
        configurator.private_key, crypto.public_key_from_b64(device.public_bytes_b64())
    )

    assert device_session_key == configurator_session_key
    assert len(device_session_key) == 32


def test_encrypt_decrypt_roundtrip():
    device = crypto.KeyPair.generate()
    configurator = crypto.KeyPair.generate()
    session_key = crypto.derive_session_key(
        configurator.private_key, crypto.public_key_from_b64(device.public_bytes_b64())
    )
    other_side_key = crypto.derive_session_key(
        device.private_key, crypto.public_key_from_b64(configurator.public_bytes_b64())
    )

    payload = {"ssid": "HospitalWing-Main", "password": "correct horse battery staple"}
    envelope = crypto.encrypt_payload(session_key, payload)

    recovered = crypto.decrypt_payload(other_side_key, envelope)
    assert recovered == payload


def test_ciphertext_never_contains_plaintext_password():
    device = crypto.KeyPair.generate()
    configurator = crypto.KeyPair.generate()
    session_key = crypto.derive_session_key(
        configurator.private_key, crypto.public_key_from_b64(device.public_bytes_b64())
    )
    password = "SuperSecretHospitalPassword123!"
    envelope = crypto.encrypt_payload(session_key, {"ssid": "x", "password": password})

    assert password not in envelope["ciphertext"]
    assert password not in envelope["nonce"]
    assert password.encode().hex() not in envelope["ciphertext"]


def test_tampered_ciphertext_is_rejected():
    """AES-GCM must detect any bit-flip: this is what stops an attacker who
    can see the encrypted traffic from silently modifying the target SSID
    or password in transit."""
    device = crypto.KeyPair.generate()
    configurator = crypto.KeyPair.generate()
    session_key = crypto.derive_session_key(
        configurator.private_key, crypto.public_key_from_b64(device.public_bytes_b64())
    )
    envelope = crypto.encrypt_payload(session_key, {"ssid": "x", "password": "y"})

    # Flip a character in the middle of the ciphertext.
    tampered = dict(envelope)
    chars = list(tampered["ciphertext"])
    idx = len(chars) // 2
    chars[idx] = "A" if chars[idx] != "A" else "B"
    tampered["ciphertext"] = "".join(chars)

    with pytest.raises(Exception):
        crypto.decrypt_payload(session_key, tampered)


def test_wrong_session_key_cannot_decrypt():
    """A third party who doesn't know either private key (e.g. joined the
    AP but never completed the ECDH handshake honestly) cannot derive the
    right session key and therefore cannot decrypt."""
    device = crypto.KeyPair.generate()
    configurator = crypto.KeyPair.generate()
    attacker = crypto.KeyPair.generate()

    real_session_key = crypto.derive_session_key(
        configurator.private_key, crypto.public_key_from_b64(device.public_bytes_b64())
    )
    envelope = crypto.encrypt_payload(real_session_key, {"ssid": "x", "password": "y"})

    attacker_guess_key = crypto.derive_session_key(
        attacker.private_key, crypto.public_key_from_b64(device.public_bytes_b64())
    )

    with pytest.raises(Exception):
        crypto.decrypt_payload(attacker_guess_key, envelope)


def test_fingerprint_is_stable_and_differs_per_key():
    a = crypto.KeyPair.generate()
    b = crypto.KeyPair.generate()
    assert a.fingerprint() != b.fingerprint()
    # Fingerprint of the same keypair is deterministic.
    assert a.fingerprint() == a.fingerprint()
