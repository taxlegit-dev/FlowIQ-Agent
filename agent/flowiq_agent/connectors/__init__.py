"""Third-party connectors, run and managed by this agent on the client's PC. Registry: connector id (as in the engine's
config/connectors.yaml and the web app's catalogue) -> class.

The owner connects an account in FlowIQ Agent > Connections (setup page); the sign-in is kept here, encrypted (accounts.py).
Each Tally run - or "Fetch now" on the setup page - fetches new data for every account the company has connected into
<agent home>/connectors/<company>/<id>/ ; that folder then goes into the company's evidence like any folder the owner added.
A connector that fails never fails the run: the last fetched files stay and the error is shown in Connections.
The FlowIQ server gets only each connection's status (no sign-in, no data) to show it in the web app.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime

from .. import workspace
from . import accounts, auth
from .amazon import Amazon
from .base import ConnectorError, Ctx, SignInExpired, load_state, root, save_state
from .flipkart import Flipkart
from .gst import GstPortal
from .zoho_crm import ZohoCrm

log = logging.getLogger("flowiq.connectors")
REGISTRY = {c.ID: c for c in (Amazon, Flipkart, GstPortal, ZohoCrm)}
_locks: dict[str, threading.Lock] = {}


def lock(cid: str) -> threading.Lock:
    """One fetch per company at a time (a Tally run and "Fetch now" never write the same folder together)."""
    return _locks.setdefault(cid, threading.Lock())


def connected(cid: str) -> dict[str, dict]:
    return {pid: r for pid, r in accounts.records(cid).items() if pid in REGISTRY}


def run_all(api, cid: str, providers: list[str] | None = None, factories: dict | None = None, http=None) -> list[dict]:
    """Fetch every connected account of the company (or only `providers`). One status per account, no company data in it."""
    out = []
    with lock(cid):
        for pid, rec in connected(cid).items():
            if providers and pid not in providers:
                continue
            cls = (factories or REGISTRY).get(pid)
            t0 = time.time()
            if not cls:
                out.append({"provider": pid, "ok": False, "files": 0, "message": "this agent version does not have this connector - update the agent"})
                continue
            c = cls()
            status, files, ctx = "connected", 0, None
            try:
                conn = auth.for_run(cid, pid, rec, api, http)
                ctx = Ctx(cid=cid, conn=conn, out=root(cid) / pid, api=api, deadline=time.time() + c.BUDGET_S)
                load_state(ctx)
                try:
                    c.fetch(ctx)
                finally:
                    save_state(ctx)
                    files = len(ctx.written)
                ok, msg = True, "; ".join(dict.fromkeys(ctx.notes))[:300]
            except SignInExpired as e:
                ok, msg, status = False, str(e)[:300], "expired"
            except ConnectorError as e:
                ok, msg, status = False, str(e)[:300], "error"
            except Exception as e:                      # unexpected: logged here (type only reaches the screens)
                log.exception("connector %s failed", pid)
                ok, msg, status = False, f"agent error ({type(e).__name__}); see the agent log on this PC", "error"
            now = datetime.now().isoformat(timespec="seconds")
            changes = {"status": status, "last_error": "" if ok else msg, "last_files": files}
            if ok:
                changes["last_fetch_at"] = now
                if ctx.account:
                    changes["options"] = {**(rec.get("options") or {}), **ctx.account}
                    if ctx.account.get("org_name") and rec.get("mode") == "flowiq":
                        changes["account_label"] = f"{REGISTRY[pid].LABEL.split(' (')[0]}: {ctx.account['org_name']}"[:80]
            accounts.update(cid, pid, **changes)
            out.append({"provider": pid, "ok": ok, "files": files, "message": msg, "seconds": round(time.time() - t0, 1), "fetched_at": now})
            log.info("connector %s for a company: %s, %d file(s)", pid, "ok" if ok else status, files)
        record(cid)
    return out


def folder_sources(cid: str) -> list[dict]:
    """The connected accounts' folders, as sources for sources.mirror (copied into the evidence like any folder the owner added)."""
    out = []
    for pid in connected(cid):
        p = root(cid) / pid
        if (p / ".flowiq_types.json").exists():                       # only once it has fetched something
            out.append({"id": f"cx-{pid}", "label": REGISTRY[pid].LABEL, "path": str(p), "connector": pid})
    return out


def record(cid: str) -> None:
    """state/connections.json - which accounts are connected and the last fetch (the engine's connector suggestions read it)."""
    p = workspace.company_dir(cid) / "state" / "connections.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        cur = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cur = {}
    cur["connectors"] = {pid: {"status": r.get("status", ""), "mode": r.get("mode", ""), "last_fetch": r.get("last_fetch_at", ""),
                               "files": r.get("last_files", 0), "message": r.get("last_error", "")} for pid, r in connected(cid).items()}
    cur["updated_at"] = datetime.now().isoformat(timespec="seconds")
    p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")


def suggestions(cid: str) -> dict:
    """The engine's suggestions for this company (written back to this PC with the run's results), with their figures."""
    try:
        return json.loads((workspace.company_dir(cid) / "connectors" / "suggestions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def report(api, companies) -> None:
    """Send each company's connections status (no sign-in, no data) so the FlowIQ web app shows it; an empty list clears it."""
    if api is None:
        return
    rows = accounts.summary()
    for k in sorted(set(companies) | {r["company_key"] for r in rows}):
        lst = [{x: v for x, v in r.items() if x != "company_key"} for r in rows if r["company_key"] == k]
        api.call("POST", "/api/agent/connectors/status", {"company_key": k, "connections": lst}, retries=1)


def signature() -> str:
    """Changes whenever a connection's status changes (the agent re-sends the status then)."""
    return json.dumps(accounts.summary(), sort_keys=True)
