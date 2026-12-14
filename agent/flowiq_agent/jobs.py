"""Jobs the FlowIQ backend gives this agent. Each job works on one company and reports progress events (no data).

run    : sync Tally (existing mirror + commit) -> copy folder sources -> encrypted bundle -> upload to the one-time URL
store  : download the engine's encrypted results -> verify -> write into the company folder
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
from pathlib import Path

from . import api as api_mod
from . import bundle, company_rules, connectors, local, paths, sources, workspace
from .tally import TallyEndpoint

log = logging.getLogger("flowiq.jobs")
BUNDLE_DIRS = ("data", "state", "findings", "review", "actions", "evidence", "profile", "outcomes", "history", "comms")
RESULT_PREFIXES = lambda cid: (f"companies/{cid}/", f"config/companies/{cid}/")  # noqa: E731
# written only on this PC (the Action Hub's approvals and sends, replies received, WhatsApp delivery, the team's contacts):
# a run's result never replaces them, so an approval made while a run is in progress is never lost
AGENT_OWNED = lambda cid: frozenset({f"companies/{cid}/actions/db_export.json", f"companies/{cid}/comms/replies_feed.json",  # noqa: E731
                                     f"companies/{cid}/actions/whatsapp_log.csv", f"companies/{cid}/evidence/replies.csv",
                                     f"config/companies/{cid}/settings.json",
                                     f"companies/{cid}/evidence/intake/overrides.json"})
_company_locks: dict[str, threading.Lock] = {}


class JobFailed(Exception):
    """Message is shown in FlowIQ: keep it free of company data."""


def company_lock(cid: str) -> threading.Lock:
    return _company_locks.setdefault(cid, threading.Lock())


def _event(client: api_mod.Api, job: dict, event: str, **info) -> None:
    client.call("POST", f"/api/agent/jobs/{job['id']}/event", {"event": event, **info})


def _sync(job: dict, ep: TallyEndpoint) -> None:
    cid, name = job["company_key"], job["tally_name"]
    t0 = time.time()
    p = workspace.run_script(["scripts/mirror_stage.py", "--company", name, "--mode", "full" if job.get("full_sync") else "auto"],
                             ep.env(), timeout=6 * 3600)
    manifests = sorted((workspace.company_dir(cid) / "staging").glob("*/manifest.json"), key=lambda m: m.stat().st_mtime)
    fresh = [m for m in manifests if m.stat().st_mtime >= t0 - 1]
    status = json.loads(fresh[-1].read_text(encoding="utf-8")).get("status") if fresh else None
    if p.returncode != 0 or status not in ("SUCCESS", "PARTIAL"):
        tail = (p.stderr or p.stdout or "")[-400:]
        hint = "Tally did not answer" if "did not answer" in tail else "the Tally fetch did not complete"
        raise JobFailed(f"Sync failed: {hint}. The last good data is kept; it resumes at the next run.")
    c = workspace.run_script(["scripts/daily_run.py", "--step", "commit", "--company", cid], timeout=3600)
    summ = json.loads((paths.WORKSPACE / "logs" / "run_summary.json").read_text(encoding="utf-8")).get(cid, {}).get("commit", {})
    if c.returncode != 0 or summ.get("status") != "ok":
        raise JobFailed("Storing the fetched Tally data failed; the last good data is kept.")


def _inflight(job_id: str) -> Path:
    return paths.HOME / "state" / f"inflight_{job_id}.json"


def run(client: api_mod.Api, job: dict, ep: TallyEndpoint, settings: dict) -> None:
    cid = job["company_key"]
    with company_lock(cid):
        _event(client, job, "started")
        if job.get("sync", True):
            _sync(job, ep)
            _event(client, job, "synced")
        cx: list[dict] = []
        if job.get("sync", True) and connectors.connected(cid):  # accounts connected on this PC (Amazon, Flipkart, GST Portal ...)
            cx = connectors.run_all(client, cid)
            try:
                connectors.report(client, [cid])
            except api_mod.ApiError as e:                    # the fetched data is used anyway; only the status screen waits
                log.warning("connector status not sent: %s", e)
        folders = settings.get("sources", {}).get(cid, []) + connectors.folder_sources(cid)
        copied = sources.mirror(folders, workspace.company_dir(cid) / "evidence", cid)
        od = workspace.company_dir(cid) / "review" / "owner_decisions.json"
        sent = [d["finding_id"] for d in _read(od, [])]
        _inflight(job["id"]).parent.mkdir(parents=True, exist_ok=True)
        _inflight(job["id"]).write_text(json.dumps(sent))
        _inflight(job["id"]).with_suffix(".rules.yaml").write_text(company_rules.read_text(cid), encoding="utf-8")
        if not (workspace.company_dir(cid) / "data").is_dir():
            raise JobFailed("No stored Tally data for this company yet: run a sync first.")
        members = [f"companies/{cid}/{d}" for d in BUNDLE_DIRS] + [f"config/companies/{cid}"]
        with local.results_lock(cid):             # never pack a file the follow-up engine is writing
            data, skipped = bundle.pack(paths.WORKSPACE, members, skip_dirs=frozenset({"drafts"}))
        enc = bundle.encrypt(base64.b64decode(job["key_b64"]), data, job["id"].encode())
        if len(enc) > int(job.get("max_bundle_bytes", 250 * 1024 * 1024)):
            raise JobFailed("The company's data bundle is larger than the processing limit.")
        api_mod.put_bytes(job["upload_url"], enc)
        _event(client, job, "uploaded", bytes=len(enc), skipped_files=len(skipped), source_files_copied=copied,
               connector_files=sum(r.get("files", 0) for r in cx), connector_errors=sum(1 for r in cx if not r.get("ok")))


def store(client: api_mod.Api, job: dict) -> None:
    cid = job["company_key"]
    with company_lock(cid):
        blob = api_mod.get_bytes(job["download_url"])
        try:
            plain = bundle.decrypt(base64.b64decode(job["key_b64"]), blob, job["id"].encode())
        except Exception:
            raise JobFailed("The result bundle could not be verified; nothing was changed.") from None
        rsnap = _inflight(job["id"]).with_suffix(".rules.yaml")
        before = company_rules.read_text(cid)
        with local.results_lock(cid):
            n = bundle.unpack(plain, paths.WORKSPACE, RESULT_PREFIXES(cid), keep=AGENT_OWNED(cid))
        if rsnap.exists():                         # rules the owner saved while this run was in progress are kept
            company_rules.merge_after_run(cid, rsnap.read_text(encoding="utf-8"), before)
            rsnap.unlink(missing_ok=True)
        inflight = _inflight(job["id"])
        sent = set(_read(inflight, []))
        if sent:                                   # owner decisions the engine applied are removed; newer ones stay
            od = workspace.company_dir(cid) / "review" / "owner_decisions.json"
            keep = [d for d in _read(od, []) if d.get("finding_id") not in sent]
            od.write_text(json.dumps(keep, ensure_ascii=False), encoding="utf-8") if keep else od.unlink(missing_ok=True)
        inflight.unlink(missing_ok=True)
        # sends, replies or delivery events that arrived while the run was in progress: the follow-up state is redone here
        local.refresh_now(cid, "run")
        _event(client, job, "stored", files=n)


def _read(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def execute(client: api_mod.Api, job: dict, ep: TallyEndpoint | None, settings: dict) -> None:
    try:
        if job["type"] == "run":
            if ep is None and job.get("sync", True):
                raise JobFailed("Tally is not connected on this agent: open FlowIQ Agent setup and connect TallyPrime.")
            run(client, job, ep, settings)
        elif job["type"] == "store":
            store(client, job)
        else:
            raise JobFailed(f"unknown job type {job['type']}")
    except JobFailed as e:
        _safe_fail(client, job, str(e))
    except api_mod.ApiError as e:
        _safe_fail(client, job, f"Transfer failed ({e.status}); it will be retried.")
    except Exception as e:                         # unexpected: log the type locally, report a generic message
        log.exception("job %s failed", job.get("id"))
        _safe_fail(client, job, f"Agent error ({type(e).__name__}); see the agent log on this PC.")


def _safe_fail(client: api_mod.Api, job: dict, msg: str) -> None:
    log.warning("job %s failed: %s", job.get("id"), msg)
    try:
        _event(client, job, "failed", error=msg[:300])
    except api_mod.ApiError:
        pass
