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


def test_explicit_salt_matches_the_old_implicit_default():
    """derive_session_key() used to pass salt=None and rely on the HKDF
    implementation's own default (RFC 5869: a string of HashLen zero
    bytes). It now passes that same value explicitly as HKDF_SALT, to
    mirror what app.js already did on the browser side. This proves the
    change is cosmetic, not a protocol break: the derived key is
    identical either way."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    device = crypto.KeyPair.generate()
    configurator = crypto.KeyPair.generate()
    shared_secret = device.private_key.exchange(configurator.public_key)

    via_explicit_salt = crypto.derive_session_key(device.private_key, configurator.public_key)
    via_implicit_none_salt = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=crypto.HKDF_INFO
    ).derive(shared_secret)

    assert via_explicit_salt == via_implicit_none_salt


def test_envelope_bound_to_device_id_rejects_a_different_device_id():
    """associated_data is authenticated: AES-GCM must refuse to decrypt if
    it does not match exactly, which is what stops a captured envelope
    from being replayed, unmodified, against a different device."""
    device = crypto.KeyPair.generate()
    configurator = crypto.KeyPair.generate()
    session_key = crypto.derive_session_key(
        configurator.private_key, crypto.public_key_from_b64(device.public_bytes_b64())
    )
    envelope = crypto.encrypt_payload(
        session_key, {"ssid": "x", "password": "y"}, associated_data=b"teton-aaaa1111"
    )

    with pytest.raises(Exception):
        crypto.decrypt_payload(session_key, envelope, associated_data=b"teton-bbbb2222")


def test_envelope_without_associated_data_stays_backward_compatible():
    device = crypto.KeyPair.generate()
    configurator = crypto.KeyPair.generate()
    session_key = crypto.derive_session_key(
        configurator.private_key, crypto.public_key_from_b64(device.public_bytes_b64())
    )
    payload = {"ssid": "x", "password": "y"}
    envelope = crypto.encrypt_payload(session_key, payload)
    assert crypto.decrypt_payload(session_key, envelope) == payload


def test_fingerprint_is_stable_and_differs_per_key():
    a = crypto.KeyPair.generate()
    b = crypto.KeyPair.generate()
    assert a.fingerprint() != b.fingerprint()
    # Fingerprint of the same keypair is deterministic.
    assert a.fingerprint() == a.fingerprint()
