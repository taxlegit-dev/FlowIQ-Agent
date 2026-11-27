"""tar.gz packing with strict extraction rules (no absolute paths, no '..', no links, size and count limits).
Mirrored in agent/flowiq_agent/bundle.py."""
import io
import os
import tarfile
from pathlib import Path, PurePosixPath

MAX_FILES = 200_000


def pack(root: Path, members: list[str], skip_dirs: frozenset[str] = frozenset()) -> bytes:
    """members: paths relative to root (files or folders). Missing members are skipped."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
        for m in members:
            p = root / m
            if not p.exists():
                continue
            files = [p] if p.is_file() else [f for f in p.rglob("*") if f.is_file() and not (set(f.relative_to(root).parts) & skip_dirs)]
            for f in files:
                if f.is_symlink():
                    continue
                tar.add(f, arcname=f.relative_to(root).as_posix(), recursive=False)
    return buf.getvalue()


def unpack(data: bytes, dest: Path, allowed_prefixes: tuple[str, ...], max_bytes: int) -> int:
    """Extract only regular files under allowed prefixes. Returns the number of files written."""
    dest = dest.resolve()
    total = count = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar:
            if not m.isfile():
                if m.isdir():
                    continue
                raise ValueError(f"bundle holds a non-file entry: {m.name}")
            name = PurePosixPath(m.name)
            if name.is_absolute() or ".." in name.parts or not any(m.name.startswith(p) for p in allowed_prefixes):
                raise ValueError(f"bundle path not allowed: {m.name}")
            total += m.size
            count += 1
            if total > max_bytes or count > MAX_FILES:
                raise ValueError("bundle exceeds the size or file-count limit")
            target = (dest / name).resolve()
            if not str(target).startswith(str(dest) + os.sep):
                raise ValueError(f"bundle path escapes the target: {m.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(m)
            with open(target, "wb") as out:
                while chunk := src.read(1 << 20):
                    out.write(chunk)
    return count
