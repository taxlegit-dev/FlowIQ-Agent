"""Connected accounts, kept on THIS PC inside the agent's encrypted settings (secure_store: AES-GCM, key protected by Windows
DPAPI for this Windows user). One record per company and connector:

  {mode: "flowiq" | "own", status: connected | error | expired, account_label, options {non-secret}, secret {sign-in},
   connected_at, last_fetch_at, last_files, last_error}

`secret` never leaves this module except to auth.py (to renew a token) - not to the setup page, the server or a log."""
from __future__ import annotations

from datetime import datetime

from .. import secure_store

KEY = "connections"
PUBLIC = ("mode", "status", "account_label", "options", "connected_at", "last_fetch_at", "last_files", "last_error")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def all_records() -> dict[str, dict[str, dict]]:
    return secure_store.load().get(KEY) or {}


def records(cid: str) -> dict[str, dict]:
    return dict(all_records().get(cid) or {})


def get(cid: str, pid: str) -> dict | None:
    return records(cid).get(pid)


def public(rec: dict) -> dict:
    """What may be shown or reported: everything but the sign-in (and no secret-looking option)."""
    out = {k: rec.get(k) for k in PUBLIC if k in rec}
    out["options"] = {k: v for k, v in (rec.get("options") or {}).items() if not any(w in k.lower() for w in ("secret", "token", "password"))}
    return out


def _mutate(fn) -> None:
    with secure_store._lock:
        s = secure_store.load()
        fn(s.setdefault(KEY, {}))
        secure_store.save(s)


def connect(cid: str, pid: str, mode: str, secret: dict, account_label: str, options: dict | None = None) -> dict:
    rec = {"mode": mode, "status": "connected", "account_label": (account_label or "")[:80], "options": options or {}, "secret": secret,
           "connected_at": _now(), "last_fetch_at": "", "last_files": 0, "last_error": ""}

    def f(store):
        old = (store.get(cid) or {}).get(pid) or {}
        if old.get("mode") == mode:                         # reconnecting the same way keeps the fetch history
            rec.update(last_fetch_at=old.get("last_fetch_at", ""), last_files=old.get("last_files", 0))
        store.setdefault(cid, {})[pid] = rec
    _mutate(f)
    return public(rec)


def update(cid: str, pid: str, **changes) -> None:
    def f(store):
        rec = (store.get(cid) or {}).get(pid)
        if rec is not None:
            sec = changes.pop("secret", None)
            if sec:
                rec.setdefault("secret", {}).update(sec)
            rec.update(changes)
    _mutate(f)


def remove(cid: str, pid: str) -> bool:
    hit = []

    def f(store):
        if (store.get(cid) or {}).pop(pid, None) is not None:
            hit.append(1)
        if cid in store and not store[cid]:
            store.pop(cid)
    _mutate(f)
    return bool(hit)


def summary() -> list[dict]:
    """Every company's connections, without sign-ins: what the FlowIQ server shows on its Connections page."""
    return [{"company_key": cid, "provider": pid, **public(rec)} for cid, recs in sorted(all_records().items()) for pid, rec in sorted(recs.items())]
