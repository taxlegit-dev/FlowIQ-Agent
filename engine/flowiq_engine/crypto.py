"""AES-256-GCM envelope for data bundles. Format: b"FIQ1" | 12-byte nonce | ciphertext+tag.
The same format is implemented in agent/flowiq_agent/bundle.py; keep them in step."""
import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"FIQ1"


def key_from_b64(k: str) -> bytes:
    key = base64.b64decode(k, validate=True)
    if len(key) != 32:
        raise ValueError("bundle key must be 32 bytes")
    return key


def encrypt(key: bytes, data: bytes, aad: bytes = b"") -> bytes:
    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, data, aad or None)


def decrypt(key: bytes, blob: bytes, aad: bytes = b"") -> bytes:
    if len(blob) < 4 + 12 + 16 or blob[:4] != MAGIC:
        raise ValueError("not a FlowIQ bundle")
    return AESGCM(key).decrypt(blob[4:16], blob[16:], aad or None)
