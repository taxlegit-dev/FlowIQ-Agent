"""Encrypted local settings. On Windows the data key is protected by DPAPI (bound to the Windows user account), so the
file is useless if copied to another machine or account. Elsewhere (development) a 0600 key file is used."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import paths

_ENTROPY = b"FlowIQ-Agent-v1"
_lock = threading.RLock()


def _dpapi(data: bytes, protect: bool) -> bytes:
    """CryptProtectData / CryptUnprotectData for the current Windows user (no UI)."""
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    keep = [ctypes.create_string_buffer(data, len(data)), ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))]  # stay alive
    src = BLOB(len(data), ctypes.cast(keep[0], ctypes.POINTER(ctypes.c_char)))
    ent = BLOB(len(_ENTROPY), ctypes.cast(keep[1], ctypes.POINTER(ctypes.c_char)))
    out = BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x01, ctypes.byref(out)):
        raise OSError("Windows could not protect or unprotect the FlowIQ settings key")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _data_key() -> bytes:
    kf = paths.HOME / "agent.key"
    if kf.exists():
        raw = kf.read_bytes()
        return _dpapi(raw, False) if os.name == "nt" else raw
    key = AESGCM.generate_key(bit_length=256)
    kf.parent.mkdir(parents=True, exist_ok=True)
    kf.write_bytes(_dpapi(key, True) if os.name == "nt" else key)
    if os.name != "nt":
        os.chmod(kf, 0o600)
    return key


def load(path: Path | None = None) -> dict:
    path = path or paths.SECURE_FILE
    if not path.exists():
        return {}
    blob = path.read_bytes()
    try:
        return json.loads(AESGCM(_data_key()).decrypt(blob[:12], blob[12:], b"settings"))
    except Exception as e:
        raise RuntimeError("FlowIQ agent settings cannot be read on this account; pair the agent again") from e


def save(data: dict, path: Path | None = None) -> None:
    path = path or paths.SECURE_FILE
    with _lock:
        nonce = os.urandom(12)
        blob = nonce + AESGCM(_data_key()).encrypt(nonce, json.dumps(data).encode(), b"settings")
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, path)


def update(**changes) -> dict:
    with _lock:
        cur = load()
    cur.update(changes)
    save(cur)
    return cur
