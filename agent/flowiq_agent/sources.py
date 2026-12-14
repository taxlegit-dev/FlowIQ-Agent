"""Folder data sources the user authorised in the agent (any local folder or network share, e.g. \\\\server\\Bills; any name).

Each folder gets a stable id (from the company and the folder's path), so its name is only a label. New or changed files are
copied into  companies/<company>/evidence/_sources/<id>/  (sub-folders kept; ZIP archives unpacked beside them) and recorded in
a manifest with size, modified time and SHA-256, so the engine processes each file once and every extracted value can be
traced back to the original file. Files deleted from the folder are removed from the copy. The source folder is only read."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import zipfile
from pathlib import Path

ALLOWED_EXT = {".pdf", ".docx", ".doc", ".txt", ".csv", ".tsv", ".eml", ".msg", ".xlsx", ".xlsm", ".xls", ".md", ".json", ".xml",
               ".html", ".htm", ".jpg", ".jpeg", ".png", ".zip"}
MAX_FILE = 25 * 1024 * 1024
MAX_FILES = 3000
MAX_ZIP_MEMBERS = 500
MAX_ZIP_TOTAL = 200 * 1024 * 1024
SKIP_NAME = re.compile(r"^(~\$|\.|thumbs\.db$|desktop\.ini$)", re.I)
HINTS = ".flowiq_types.json"        # written by the agent's connectors (connectors/base.py): file -> evidence type, period


def label_ok(label: str) -> str:
    lab = re.sub(r"[^A-Za-z0-9 _&().,-]+", "", label or "").strip()[:60]
    if not lab:
        raise ValueError("Give the folder a short name (letters and numbers).")
    return lab


def clean_path(path: str) -> str:
    """A path as people paste it: Windows "Copy as path" adds quotes; spaces and a trailing slash are harmless."""
    p = str(path or "").strip().strip('"').strip("'").strip()
    return p.rstrip("\\/") if len(p) > 3 else p


def check_folder(path: str) -> Path:
    raw = clean_path(path)
    if not raw:
        raise ValueError("Choose a folder: click Browse, or paste the folder's full path (for example C:\\Users\\you\\Documents\\Contacts).")
    p = Path(os.path.expandvars(raw)).expanduser()
    if p.is_file():
        raise ValueError(f"'{raw}' is a file - choose the folder it is in.")
    if not p.is_dir():
        raise ValueError(f"'{raw}' was not found on this PC. Check the spelling, or click Browse to pick the folder.")
    if not os.access(p, os.R_OK):
        raise ValueError("This Windows account cannot read that folder.")
    return p.resolve()


def source_id(cid: str, path: str) -> str:
    """Stable id for a company's folder: the same folder always maps to the same copy, whatever it is called."""
    norm = os.path.normcase(os.path.normpath(str(path).strip()))
    return hashlib.sha1(f"{cid}|{norm}".encode("utf-8")).hexdigest()[:12]


def with_ids(cid: str, lst: list[dict]) -> list[dict]:
    """Older settings have no id: give every source one (derived from its path, so it never changes)."""
    return [{**s, "id": s.get("id") or source_id(cid, s.get("path", ""))} for s in lst or []]


def _wanted(f: Path) -> bool:
    return f.is_file() and not f.is_symlink() and not SKIP_NAME.search(f.name) and f.suffix.lower() in ALLOWED_EXT


def scan(src: Path) -> dict[str, tuple[int, float]]:
    """rel path -> (size, mtime) of the files FlowIQ would read (cheap: no file is opened)."""
    out: dict[str, tuple[int, float]] = {}
    for f in src.rglob("*"):
        if len(out) >= MAX_FILES:
            break
        try:
            if not _wanted(f):
                continue
            st = f.stat()
            if st.st_size > MAX_FILE:
                continue
            out[f.relative_to(src).as_posix()] = (st.st_size, round(st.st_mtime, 3))
        except OSError:
            continue
    return out


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _unzip(zf: Path, dest: Path) -> list[tuple[str, int, str]]:
    """Unpack a ZIP safely next to its copy (no path escape, allowed types only, size limits). -> [(rel, size, sha256)]"""
    out, total = [], 0
    try:
        with zipfile.ZipFile(zf) as z:
            for i in z.infolist()[:MAX_ZIP_MEMBERS]:
                name = i.filename.replace("\\", "/")
                if i.is_dir() or name.startswith("/") or ".." in name.split("/") or SKIP_NAME.search(Path(name).name):
                    continue
                ext = Path(name).suffix.lower()
                if ext not in ALLOWED_EXT or ext == ".zip" or i.file_size > MAX_FILE or total + i.file_size > MAX_ZIP_TOTAL:
                    continue
                t = dest / name
                t.parent.mkdir(parents=True, exist_ok=True)
                with z.open(i) as r, open(t, "wb") as w:
                    shutil.copyfileobj(r, w)
                total += i.file_size
                out.append((name, i.file_size, _sha256(t)))
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return out
    return out


def manifest_path(evidence_dir: Path, sid: str) -> Path:
    return evidence_dir / "_sources" / f"{sid}.manifest.json"


def changed(cid: str, folder_sources: list[dict], evidence_dir: Path) -> list[str]:
    """Ids of the sources whose folder differs from the last copy (new, edited or deleted files). Nothing is copied."""
    out = []
    for s in with_ids(cid, folder_sources):
        try:
            src = check_folder(s["path"])
        except ValueError:
            continue
        man = _read(manifest_path(evidence_dir, s["id"]), {}).get("files", {})
        now = scan(src)
        old = {k: (v["size"], v["mtime"]) for k, v in man.items()}
        if now != old:
            out.append(s["id"])
    return out


def mirror(folder_sources: list[dict], evidence_dir: Path, cid: str = "") -> int:
    """Copy new / changed files, record them (size, modified time, SHA-256), drop copies of deleted files and write the list of
    sources for the engine. Never deletes or edits anything in the source folder. Returns the number of files copied."""
    copied = 0
    root = evidence_dir / "_sources"
    reg = []
    for s in with_ids(cid, folder_sources):
        sid, dest = s["id"], root / s["id"]
        mp = manifest_path(evidence_dir, sid)
        man = _read(mp, {"files": {}})
        files: dict = man.get("files", {})
        entry = {"id": sid, "label": s.get("label", ""), "path": s.get("path", ""), "added_at": s.get("added_at", ""), "status": "ok",
                 **({"connector": s["connector"]} if s.get("connector") else {})}
        try:
            src = check_folder(s["path"])
        except ValueError as e:
            reg.append({**entry, "status": str(e), "files": len(files)})
            continue
        now = scan(src)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        hints = _read(src / HINTS, {}).get("files", {}) if s.get("connector") else {}   # a connector's folder labels its files
        for rel, (size, mtime) in now.items():
            old = files.get(rel)
            hint = hints.get(rel.replace("\\", "/")) or {}
            if old and old.get("size") == size and old.get("mtime") == mtime and (dest / rel).exists():
                old["last_seen"] = stamp
                if hint.get("type"): old.update(hint_type=hint["type"], hint_period=hint.get("period", ""))
                continue
            f, t = src / rel, dest / rel
            try:
                t.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, t)
                rec = {"size": size, "mtime": mtime, "sha256": _sha256(t), "first_seen": (old or {}).get("first_seen", stamp),
                       "last_seen": stamp, "changed_at": stamp, "original": str(f)}
                if hint.get("type"): rec.update(hint_type=hint["type"], hint_period=hint.get("period", ""))
                if t.suffix.lower() == ".zip":   # the archive's files are read, not the archive
                    zd = t.with_name(t.name + ".d")
                    shutil.rmtree(zd, ignore_errors=True)
                    rec["members"] = [{"rel": f"{rel}.d/{n}", "size": sz, "sha256": h} for n, sz, h in _unzip(t, zd)]
                files[rel] = rec
                copied += 1
            except OSError:
                continue
        for rel in [r for r in files if r not in now]:   # deleted from the folder: the copy goes too
            t = dest / rel
            try:
                t.unlink(missing_ok=True)
                if t.suffix.lower() == ".zip":
                    shutil.rmtree(t.with_name(t.name + ".d"), ignore_errors=True)
            except OSError:
                pass
            files.pop(rel, None)
        _write(mp, {"id": sid, "label": entry["label"], "path": entry["path"], "updated_at": stamp, "files": files})
        reg.append({**entry, "files": len(files), "last_copied": stamp})
    if folder_sources or root.exists():
        _write(root / "sources.json", {"updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "sources": reg})
    return copied


def status(cid: str, sid: str, evidence_dir: Path) -> dict:
    """What FlowIQ has done with a folder, for the agent screen: files copied, and how the last run classified them."""
    man = _read(manifest_path(evidence_dir, sid), {})
    summ = _read(evidence_dir / "intake" / "summary.json", {}).get("sources", {}).get(sid, {})
    return {"files": len(man.get("files", {})), "last_copied": man.get("updated_at", ""), "processed_at": summ.get("processed_at", ""),
            "accepted": summ.get("accepted", 0), "review": summ.get("review", 0), "held": summ.get("held", 0),
            "unsupported": summ.get("unsupported", 0)}
