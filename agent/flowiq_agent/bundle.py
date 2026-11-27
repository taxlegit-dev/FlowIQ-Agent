"""Encrypted tar.gz bundles exchanged with the FlowIQ engine. Same format as engine/flowiq_engine/{crypto,bundle}.py."""
from __future__ import annotations

import io
import os
import tarfile
from pathlib import Path, PurePosixPath

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"FIQ1"
MAX_FILE_MB = 50          # a single evidence file larger than this is left out of the bundle (listed in the skip log)


def encrypt(key: bytes, data: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, data, aad)


def decrypt(key: bytes, blob: bytes, aad: bytes) -> bytes:
    if blob[:4] != MAGIC or len(blob) < 32:
        raise ValueError("not a FlowIQ bundle")
    return AESGCM(key).decrypt(blob[4:16], blob[16:], aad)


def pack(root: Path, members: list[str], skip_dirs: frozenset[str] = frozenset()) -> tuple[bytes, list[str]]:
    buf, skipped = io.BytesIO(), []
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
        for m in members:
            p = root / m
            if not p.exists():
                continue
            for f in ([p] if p.is_file() else sorted(p.rglob("*"))):
                if not f.is_file() or f.is_symlink() or set(f.relative_to(root).parts) & skip_dirs:
                    continue
                if f.stat().st_size > MAX_FILE_MB * 1024 * 1024:
                    skipped.append(f.relative_to(root).as_posix())
                    continue
                tar.add(f, arcname=f.relative_to(root).as_posix(), recursive=False)
    return buf.getvalue(), skipped


def unpack(data: bytes, dest: Path, allowed_prefixes: tuple[str, ...], max_bytes: int = 2 * 1024 ** 3,
           keep: frozenset[str] = frozenset()) -> int:
    """Write the result files. Paths in `keep` are owned by this PC (approvals, replies, delivery logs): never replaced."""
    dest, total, n = dest.resolve(), 0, 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar:
            if m.isdir():
                continue
            name = PurePosixPath(m.name)
            if (not m.isfile() or name.is_absolute() or ".." in name.parts
                    or not any(m.name.startswith(p) for p in allowed_prefixes)):
                raise ValueError(f"result bundle path not allowed: {m.name}")
            if m.name in keep:
                continue
            total += m.size
            if total > max_bytes:
                raise ValueError("result bundle too large")
            target = (dest / name).resolve()
            if not str(target).startswith(str(dest) + os.sep):
                raise ValueError("result bundle path escapes the workspace")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".part")
            with open(tmp, "wb") as out:
                src = tar.extractfile(m)
                while chunk := src.read(1 << 20):
                    out.write(chunk)
            os.replace(tmp, target)
            n += 1
    return n
