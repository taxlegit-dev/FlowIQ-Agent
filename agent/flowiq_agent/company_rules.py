"""Each company's own rules file on this PC (automation/config/companies/<id>/rules.yaml, merged over the global rules by the
use cases). The FlowIQ web app's Rules page reads it and saves the owner's changes here through the relay; the file never
leaves the PC except inside the company's encrypted job bundle. Other companies' files are never touched.

A run can be in progress while the owner saves: the engine returns the rules file it worked with (it adds the use-case
selection and Claude's penalty-ledger review). merge_after_run() keeps every value the owner changed during the run."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path

import yaml

from . import paths

MAX_BYTES = 256 * 1024
KEEP_BACKUPS = 20


class RulesFileError(Exception):
    pass


def rules_path(cid: str) -> Path:
    return paths.WORKSPACE / "config" / "companies" / cid / "rules.yaml"


def read_text(cid: str) -> str:
    p = rules_path(cid)
    return p.read_text(encoding="utf-8") if p.exists() else ""


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse(text: str) -> dict:
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise RulesFileError("the rules file is too large")
    try:
        d = yaml.safe_load(text) if text.strip() else {}
    except yaml.YAMLError:
        raise RulesFileError("the new rules file is not valid") from None
    if d is None:
        d = {}
    if not isinstance(d, dict):
        raise RulesFileError("the new rules file is not valid")
    return d


def _write(cid: str, text: str) -> None:
    p = rules_path(cid)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        stamp = dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
        p.with_name(f"rules.yaml.bak_{stamp}").write_bytes(p.read_bytes())
        baks = sorted(p.parent.glob("rules.yaml.bak_*"))
        for old in baks[:-KEEP_BACKUPS]:
            old.unlink(missing_ok=True)
    tmp = p.with_name("rules.yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def get(cid: str, profile_file: Path) -> dict:
    text = read_text(cid)
    prof = None
    try:
        P = json.loads(profile_file.read_text(encoding="utf-8"))
        prof = {"profiled_at": P.get("profiled_at"), "use_cases": P.get("use_cases") or {}}
    except (OSError, ValueError):
        pass
    return {"rules_yaml": text, "sha": sha(text), "profile": prof}


def put(cid: str, text: str, base_sha: str, changes: list, by: str) -> dict:
    cur = read_text(cid)
    if base_sha != sha(cur):
        raise RulesFileError("These rules were changed since you opened them (another user or a run). Reload and try again.")
    _parse(text)
    _write(cid, text)
    log = paths.WORKSPACE / "logs" / "rules_changes.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), "company": cid, "source": "FlowIQ Rules page",
                            "by": by[:120], "changes": changes[:500]}, ensure_ascii=False, default=str) + "\n")
    return {"sha": sha(text)}


# ----------------------------------------------------------------------------- run in progress: keep the owner's edits
def _leaves(d: dict, pre: str = "") -> dict:
    out = {}
    for k, v in (d or {}).items():
        key = f"{pre}{k}"
        if isinstance(v, dict):
            out.update(_leaves(v, key + "."))       # an empty section holds no value: nothing to keep
        else:
            out[key] = v
    return out


def _set(d: dict, path: str, v) -> None:
    ks = path.split(".")
    for k in ks[:-1]:
        if not isinstance(d.get(k), dict):
            d[k] = {}
        d = d[k]
    d[ks[-1]] = v


def _drop(d: dict, path: str) -> None:
    ks = path.split(".")
    for k in ks[:-1]:
        d = d.get(k)
        if not isinstance(d, dict):
            return
    d.pop(ks[-1], None)


def merge_after_run(cid: str, sent_text: str, before_store_text: str) -> bool:
    """sent_text: the file packed into the job; before_store_text: the file just before the results were unpacked.
    If the owner changed rules in between, re-apply exactly those changes over the file the engine returned."""
    if sha(sent_text) == sha(before_store_text):
        return False
    try:
        sent, mine, theirs = _parse(sent_text), _parse(before_store_text), _parse(read_text(cid))
    except RulesFileError:
        _write(cid, before_store_text)            # cannot merge safely: the owner's file wins
        return True
    a, b = _leaves(sent), _leaves(mine)
    for k in set(a) | set(b):
        if k not in b:
            _drop(theirs, k)
        elif a.get(k, object()) != b[k]:
            _set(theirs, k, b[k])
    head = f"# {cid} - company rules (merged over config/rules.yaml). Owner changes made during a run kept {dt.datetime.now():%Y-%m-%d %H:%M}\n"
    _write(cid, head + yaml.safe_dump(theirs, sort_keys=False, allow_unicode=True))
    return True
