from __future__ import annotations

import hmac
import os
import struct
from functools import lru_cache

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

NONCE_SIZE = 12
KEY_SIZE = 32
SALT_SIZE = 4
ENC_PREFIX_SIZE = SALT_SIZE + 8


class CryptoError(ValueError):
    pass


def generate_psk() -> bytes:
    return os.urandom(32)


def derive_session_key(psk: bytes, client_random: bytes, server_random: bytes) -> bytes:
    if len(client_random) != 32 or len(server_random) != 32:
        raise CryptoError("randoms must be 32 bytes")
    hkdf = HKDF(algorithm=hashes.SHA256(), length=KEY_SIZE, salt=psk, info=b"southbridge-session-v1")
    return hkdf.derive(client_random + server_random)


def generate_random() -> bytes:
    return os.urandom(32)


PAIR_SALT = b"southbridge-pair-v1"
PAIR_INFO = b"southbridge-pair-psk-v1"


def derive_pair_key(pair_code: str, client_random: bytes, server_random: bytes) -> bytes:
    """Key used to wrap the PSK during the 6-digit pairing wizard (both ends derive it)."""
    if len(client_random) != 32 or len(server_random) != 32:
        raise CryptoError("randoms must be 32 bytes")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_SIZE,
        salt=PAIR_SALT,
        info=PAIR_INFO + client_random + server_random,
    )
    return hkdf.derive(pair_code.encode("utf-8"))


def _nonce(salt: bytes, counter: int) -> bytes:
    if len(salt) != SALT_SIZE:
        raise CryptoError("bad salt")
    return salt + struct.pack("<Q", counter)


@lru_cache(maxsize=16)
def _cached_aesgcm(key: bytes) -> AESGCM:
    return AESGCM(key)


def encrypt_payload(
    key: bytes,
    salt: bytes,
    counter: int,
    plaintext: bytes,
    cipher: AESGCM | None = None,
) -> bytes:
    """Returns salt(4) || counter(8) || AES-GCM(ciphertext+tag)."""
    aes = cipher if cipher is not None else _cached_aesgcm(key)
    nonce = _nonce(salt, counter)
    ct = aes.encrypt(nonce, plaintext, None)
    return salt + struct.pack("<Q", counter) + ct


def decrypt_payload(key: bytes, blob: bytes, cipher: AESGCM | None = None) -> bytes:
    if len(blob) < ENC_PREFIX_SIZE + 16:
        raise CryptoError("ciphertext too short")
    salt = blob[:SALT_SIZE]
    counter = struct.unpack("<Q", blob[SALT_SIZE:ENC_PREFIX_SIZE])[0]
    aes = cipher if cipher is not None else _cached_aesgcm(key)
    try:
        return aes.decrypt(_nonce(salt, counter), blob[ENC_PREFIX_SIZE:], None)
    except InvalidTag as exc:
        raise CryptoError("authentication tag mismatch") from exc


def sign_nonce(private_key: ec.EllipticCurvePrivateKey, nonce: bytes) -> bytes:
    return private_key.sign(nonce + b"southbridge-auth-v1", ec.ECDSA(hashes.SHA256()))


def verify_nonce(public_key: ec.EllipticCurvePublicKey, nonce: bytes, signature: bytes) -> bool:
    try:
        public_key.verify(signature, nonce + b"southbridge-auth-v1", ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        # A malformed/empty signature is a failed verification, not a crash.
        return False


def hmac_eq(a: bytes, b: bytes) -> bool:
    return hmac.compare_digest(a, b)
