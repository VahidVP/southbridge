from __future__ import annotations

import json
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec

from southbridged.protocol.crypto import (
    CryptoError,
    decrypt_payload,
    derive_pair_key,
    derive_session_key,
    encrypt_payload,
    generate_psk,
    generate_random,
    sign_nonce,
    verify_nonce,
)

VECTORS_PATH = Path(__file__).resolve().parents[2] / "protocol" / "test_vectors.json"


def test_session_key_symmetric_and_deterministic() -> None:
    psk = bytes(range(32))
    cr = bytes([1]) * 32
    sr = bytes([2]) * 32
    k1 = derive_session_key(psk, cr, sr)
    assert k1 == derive_session_key(psk, cr, sr)
    assert len(k1) == 32
    assert derive_session_key(psk, sr, cr) != k1


def test_encrypt_decrypt_roundtrip() -> None:
    key = generate_psk()
    blob = encrypt_payload(key, b"\x01\x02\x03\x04", 7, b"nonce is signed")
    assert decrypt_payload(key, blob) == b"nonce is signed"


def test_decrypt_rejects_tampering() -> None:
    key = generate_psk()
    blob = bytearray(encrypt_payload(key, b"abcd", 1, b"payload"))
    blob[-1] ^= 0xFF
    try:
        decrypt_payload(key, bytes(blob))
    except CryptoError:
        pass
    else:
        raise AssertionError("tampered ciphertext accepted")


def test_biometric_signature_vectors() -> None:
    vec = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))["biometric"]
    priv = ec.derive_private_key(int(vec["priv_int_hex"], 16), ec.SECP256R1())
    pub = priv.public_key()
    nonce = bytes.fromhex(vec["nonce_hex"])
    sig = sign_nonce(priv, nonce)
    assert verify_nonce(pub, nonce, sig)
    assert not verify_nonce(pub, nonce + b"x", sig)


def test_random_sizes() -> None:
    assert len(generate_random()) == 32
    assert len(generate_psk()) == 32


def test_pair_key_matches_shared_vector() -> None:
    vec = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))["pairing"]
    key = derive_pair_key(
        vec["pair_code"],
        bytes.fromhex(vec["client_random_hex"]),
        bytes.fromhex(vec["server_random_hex"]),
    )
    assert key.hex() == vec["pair_key_hex"]
    # Pair code changes completely change the key (no partial leakage).
    assert (
        derive_pair_key(
            "654321",
            bytes.fromhex(vec["client_random_hex"]),
            bytes.fromhex(vec["server_random_hex"]),
        ).hex()
        != vec["pair_key_hex"]
    )
