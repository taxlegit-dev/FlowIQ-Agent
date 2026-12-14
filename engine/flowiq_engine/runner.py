"""Runs one company job: decrypt bundle -> temporary install tree -> existing FlowIQ steps + Claude judgement -> encrypted
result bundle -> wipe. The legacy scripts run unchanged in a subprocess, exactly as they run on the PC today."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx
import yaml
from pydantic import BaseModel, Field

from . import bundle, crypto
from .ai.client import AIError, Claude
from .ai.tasks import CompanyView, ReviewPolicy, classify_document, classify_penalty_ledgers, review_applicability, review_findings
from .settings import LEGACY, SETTINGS

log = logging.getLogger("flowiq.runner")
REVIEWER = "FlowIQ Review"
RESULT_DIRS = ("findings", "review", "actions", "outcomes", "history", "profile", "reports", "comms", "evidence/intake", "connectors")
RESULT_FILES = ("evidence/evidence_index.csv", "evidence/sources_status.json", "state/data_inventory.json", "state/penalty_review.json")


class JobError(Exception):
    """Safe to show: never contains company data."""


class Policy(BaseModel):
    min_confidence: float = Field(0.7, ge=0, le=1)
    drop_review_amount: float = Field(100000, ge=0)


class JobRequest(BaseModel):
    job_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    company_key: str = Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")
    tally_name: str = Field(min_length=1, max_length=200)
    # recheck: no Tally fetch, no reports - after a rule or use-case change. actions: only the owner's Keep / Drop decisions
    # are applied and the actions + follow-ups prepared (no detection, no review) - seconds, for a decision in the Action Hub
    # evidence: files in the owner's folders changed - read them; the checks are redone only when validated data changed
    mode: Literal["daily", "on_demand", "profile", "recheck", "actions", "evidence"] = "daily"
    active_use_cases: list[str] = Field(default_factory=list, max_length=100)
    preview_only: bool = False
    timezone: str = Field("Asia/Kolkata", pattern=r"^[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}$")   # the company's own time zone: "today", send times
    bundle_url: str
    result_url: str
    key_b64: str
    policy: Policy = Policy()


def _check_url(u: str) -> None:
    p = urlparse(u)
    hosts = [h.strip() for h in os.environ.get("FLOWIQ_STORAGE_HOSTS", ".amazonaws.com,localhost,127.0.0.1,minio").split(",") if h.strip()]
    is_local = p.hostname in ("localhost", "127.0.0.1", "minio")
    allowed_schemes = ("https", "http") if is_local or os.environ.get("FLOWIQ_ALLOW_HTTP_STORAGE") == "true" else ("https",)
    if p.scheme not in allowed_schemes or not p.hostname or not any(p.hostname == h.lstrip(".") or p.hostname.endswith(h) for h in hosts):
        raise JobError("storage URL is not on an allowed host")


def _py(tree: Path, *args: str, timeout: int | None = None) -> subprocess.CompletedProcess:
    tz = (tree / ".tz").read_text(encoding="utf-8").strip() if (tree / ".tz").exists() else ""
    env = dict(
        os.environ,
        **({"TZ": tz} if tz else {}),
        HOME=str(tree),
        PYTHONIOENCODING="utf-8",
        MPLCONFIGDIR=str(tree / ".mpl"),
        # the steps run in a child Python: give it the same import path as this process (Vercel installs the
        # dependencies at start-up into a folder only this process knows about)
        PYTHONPATH=os.pathsep.join(p for p in sys.path if p),
    )
    return subprocess.run([sys.executable, *args], cwd=tree, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout or SETTINGS.step_timeout_s)


def _step(tree: Path, cid: str, step: str) -> str:
    """One daily_run step. daily_run records each step's status in logs/run_summary.json (it never raises)."""
    try:
        p = _py(tree, "scripts/daily_run.py", "--step", step, "--company", cid)
    except subprocess.TimeoutExpired:
        log.warning("step %s timed out", step)
        return "timeout"
    summ = _json(tree / "logs" / "run_summary.json", {}).get(cid, {}).get(step, {})
    if p.returncode != 0:
        log.warning("step %s exited %s: stderr=%s stdout=%s", step, p.returncode, p.stderr.strip(), p.stdout.strip())
        return "failed"
    st = summ.get("status", "ok")
    if st != "ok":
        log.warning("step %s recorded status %s: error=%s", step, st, summ.get("error"))
    return st


def _json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_yaml(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _prepare_tree(tree: Path, req: JobRequest) -> None:
    (tree / ".tz").write_text(req.timezone, encoding="utf-8")          # every step runs on the company's own calendar
    shutil.copytree(LEGACY / "scripts", tree / "scripts")
    shutil.copytree(LEGACY / "config", tree / "config", ignore=shutil.ignore_patterns("companies"))
    for d in ("companies", "logs", "inbox"):
        (tree / d).mkdir(exist_ok=True)
    if (LEGACY / "RULES_INPUT.xlsx").exists():
        shutil.copy2(LEGACY / "RULES_INPUT.xlsx", tree / "RULES_INPUT.xlsx")
    _write_yaml(tree / "config" / "companies.yaml", {"companies": [
        {"tally_name": req.tally_name, "enabled": True, "preview_only": req.preview_only}]})


def _apply_activation(tree: Path, cid: str, active: list[str]) -> None:
    """Only activated use cases run: the server's activation list is written over the company's rules each run."""
    known = list((yaml.safe_load((tree / "config" / "rules.yaml").read_text(encoding="utf-8")) or {}).get("use_cases", {}))
    p = tree / "config" / "companies" / cid / "rules.yaml"
    cur = (yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else None) or {}
    ucs = cur.setdefault("use_cases", {})
    for uc in known:
        ucs.setdefault(uc, {})["enabled"] = uc in active
    _write_yaml(p, cur)


def _penalty_review(tree: Path, cid: str, claude: Claude) -> str:
    p = _py(tree, "scripts/rules_sheet.py", "penalty-candidates", "--company", cid, timeout=120)
    try:
        cand = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return "skipped"
    if not cand.get("new"):
        return "nothing new"
    out = classify_penalty_ledgers(claude, cand)
    s = _py(tree, "scripts/rules_sheet.py", "penalty-save", "--company", cid, "--ledgers", "|".join(out.selected), timeout=120)
    return "saved" if s.returncode == 0 else "rejected"


def _record(tree: Path, cid: str, decisions: list[dict], by: str, name: str) -> None:
    if not decisions:
        return
    f = tree / "companies" / cid / "review" / f"{name}_{time.strftime('%Y%m%d%H%M%S')}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps([{k: d[k] for k in ("finding_id", "decision", "reason", "check") if k in d} for d in decisions], ensure_ascii=False), encoding="utf-8")
    _py(tree, "scripts/finding_review.py", "record", cid, str(f.relative_to(tree)), by, timeout=120)


def _apply_owner_decisions(tree: Path, cid: str) -> int:
    owner = tree / "companies" / cid / "review" / "owner_decisions.json"
    owner_list = _json(owner, [])
    _record(tree, cid, [d for d in owner_list if d.get("decision") in ("keep", "drop")], "Owner", "owner_applied")
    owner.unlink(missing_ok=True)
    no_path = tree / "companies" / cid / "review" / "needs_owner.json"
    if no_path.exists():                          # the decided items leave "Needs your decision"
        decided = _json(tree / "companies" / cid / "review" / "review_state.json", {})
        old = _json(no_path, {})
        old["items"] = [x for x in old.get("items", []) if x.get("finding_id") not in decided]
        no_path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    return len(owner_list)


def _actions_only(req: JobRequest, tree: Path, cid: str, key: bytes, aad: bytes, started: float) -> dict:
    """Keep / Drop by the owner: no detection and no review are needed - the decisions are recorded (mandatory review is
    the owner's own decision here), then the actions, follow-ups and daily figures are prepared."""
    n = _apply_owner_decisions(tree, cid)
    steps = {"owner_decisions": str(n), "actions": _step(tree, cid, "actions")}
    base = f"companies/{cid}/"
    members = [base + d for d in RESULT_DIRS] + [base + f for f in RESULT_FILES] + [f"config/companies/{cid}"]
    out = crypto.encrypt(key, bundle.pack(tree, members), aad)
    put = httpx.put(req.result_url, content=out, headers={"Content-Type": "application/octet-stream"}, timeout=120)
    if put.status_code not in (200, 204):
        raise JobError(f"result upload failed (HTTP {put.status_code})")
    return {"job_id": req.job_id, "status": "ok", "steps": steps, "summary": _summary(tree, cid, None, n),
            "seconds": round(time.time() - started, 1), "result_bytes": len(out)}


def run_job(req: JobRequest, claude: Claude | None = None) -> dict:
    started = time.time()
    _check_url(req.bundle_url)
    _check_url(req.result_url)
    key = crypto.key_from_b64(req.key_b64)
    aad = req.job_id.encode()
    cid = req.company_key
    work = Path(tempfile.mkdtemp(prefix="fiq-", dir=SETTINGS.work_dir))
    tree = work / "tree"
    tree.mkdir()
    steps: dict[str, str] = {}
    try:
        limit = SETTINGS.max_bundle_mb * 1024 * 1024
        with httpx.stream("GET", req.bundle_url, timeout=120) as r:
            if r.status_code != 200:
                raise JobError(f"bundle download failed (HTTP {r.status_code})")
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > limit:
                    raise JobError("bundle is larger than the engine limit")
        try:
            plain = crypto.decrypt(key, bytes(buf), aad)
        except Exception:
            raise JobError("bundle could not be decrypted") from None
        _prepare_tree(tree, req)
        bundle.unpack(plain, tree, (f"companies/{cid}/", f"config/companies/{cid}/"), limit * 4)
        del buf, plain
        if not (tree / "companies" / cid / "data").is_dir():
            raise JobError("bundle has no stored Tally data for this company; run a Tally sync first")
        _apply_activation(tree, cid, req.active_use_cases)
        claude = claude or Claude(SETTINGS.anthropic_key)

        if req.mode == "actions":
            return _actions_only(req, tree, cid, key, aad, started)
        intake = _intake(tree, cid, claude, started + min(SETTINGS.job_budget_s / 3, 600))
        steps["documents"] = intake.get("step", "ok")
        if req.mode == "evidence" and not intake.get("affected_use_cases"):
            return _evidence_only(req, tree, cid, key, aad, started, steps, intake)
        if req.mode not in ("recheck", "evidence"):   # a re-check after an owner change keeps the last penalty-ledger review
            try:
                steps["penalty_ledgers"] = _penalty_review(tree, cid, claude)
            except (AIError, subprocess.TimeoutExpired) as e:
                steps["penalty_ledgers"] = "skipped"
                log.warning("penalty review skipped: %s", type(e).__name__)
        steps["rules"] = _step(tree, cid, "rules")
        if steps["rules"] != "ok":
            raise JobError("use-case rules failed; the last good results on the PC are kept")

        owner = tree / "companies" / cid / "review" / "owner_decisions.json"
        owner_list = _json(owner, [])
        _record(tree, cid, [d for d in owner_list if d.get("decision") in ("keep", "drop")], "Owner", "owner_applied")
        owner.unlink(missing_ok=True)
        steps["evidence"] = _step(tree, cid, "evidence")
        steps["connections"] = _connections(tree, cid)
        steps["review_list"] = _step(tree, cid, "review")

        pending = _json(tree / "companies" / cid / "review" / "pending_review.json", {}).get("findings", [])
        deadline = started + SETTINGS.job_budget_s - 90          # leave time for actions, reports and upload
        rv = review_findings(claude, CompanyView(tree, cid), pending, ReviewPolicy(**req.policy.model_dump()), deadline) if pending else None
        no_path = tree / "companies" / cid / "review" / "needs_owner.json"
        if rv:
            _record(tree, cid, rv.record, REVIEWER, "decisions")
            no_path.write_text(
                json.dumps({"as_of": time.strftime("%Y-%m-%dT%H:%M:%S"), "items": rv.needs_owner, "rule_suggestions": rv.suggestions},
                           ensure_ascii=False), encoding="utf-8")
        elif no_path.exists():                    # nothing new to review: drop items the owner has decided or that no longer exist
            decided = _json(tree / "companies" / cid / "review" / "review_state.json", {})
            try:
                current = {r.split(",", 1)[0] for r in open(tree / "companies" / cid / "findings" / "findings_latest.csv", encoding="utf-8").read().splitlines()[1:]}
            except OSError:
                current = set()
            old = _json(no_path, {})
            left = [x for x in old.get("items", []) if x.get("finding_id") not in decided and x.get("finding_id") in current]
            # items held for the owner by an earlier version become "Check first" actions (no separate findings approval)
            _record(tree, cid, [{"finding_id": x["finding_id"], "decision": "keep", "check": True,
                                 "reason": f"Check first - FlowIQ's review thinks this may not be an issue: {x.get('reason', '')}".strip()}
                                for x in left], REVIEWER, "check_first")
            old["items"] = []
            no_path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

        prof = tree / "companies" / cid / "profile" / "profile.json"
        if req.mode == "profile" or not prof.exists():
            _py(tree, "scripts/company_profile.py", "run", cid, timeout=150)
            if prof.exists() and time.time() < started + SETTINGS.job_budget_s - 60:
                try:
                    ap = review_applicability(claude, _json(prof, {}))
                    (prof.parent / "review.json").write_text(ap.model_dump_json(), encoding="utf-8")
                    steps["applicability"] = "reviewed"
                except AIError:
                    steps["applicability"] = "skipped"

        steps["actions"] = _step(tree, cid, "actions")
        if req.mode == "daily":
            steps["mis"] = _step(tree, cid, "mis")
        if req.mode not in ("recheck", "evidence"):     # reports are rebuilt by the daily run, not for each changed file
            steps["reports"] = _step(tree, cid, "reports")

        base = f"companies/{cid}/"
        members = [base + d for d in RESULT_DIRS] + [base + f for f in RESULT_FILES] + [f"config/companies/{cid}"]
        out = crypto.encrypt(key, bundle.pack(tree, members), aad)
        put = httpx.put(req.result_url, content=out, headers={"Content-Type": "application/octet-stream"}, timeout=120)
        if put.status_code not in (200, 204):
            raise JobError(f"result upload failed (HTTP {put.status_code})")
        return {"job_id": req.job_id, "status": "ok", "steps": steps,
                "summary": {**_summary(tree, cid, rv, len(owner_list)), **_docs(intake), "connector_suggestions": _suggestions(tree, cid)},
                "seconds": round(time.time() - started, 1), "result_bytes": len(out)}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _intake(tree: Path, cid: str, claude: Claude, deadline: float) -> dict:
    """Documents in the owner's folders (copied by the agent): classify new / changed files (structure first, then FlowIQ's AI
    review on a sample with secret columns removed), extract and check their data. Never fatal: on any problem the last good
    classification stays and the run goes on."""
    base = tree / "companies" / cid / "evidence"
    if not (base / "_sources" / "sources.json").exists() and not (base / "intake").exists():
        return {"step": "no folders"}
    try:
        r = _py(tree, "scripts/evidence_intake.py", "scan", cid, timeout=900)
        if r.returncode != 0:
            log.warning("document scan failed: %s", (r.stderr or "")[-300:])
            return {"step": "failed"}
        pend = _json(base / "intake" / "pending_ai.json", {})
        decisions: dict = {}
        cat = pend.get("catalogue", {})

        def one(item: dict) -> None:
            if time.time() > deadline:
                return                                     # left pending: read in the next run
            try:
                decisions[item["sha"]] = classify_document(claude, cat, item).model_dump()
            except AIError as e:
                decisions[item["sha"]] = {"error": type(e).__name__}

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(one, pend.get("files", [])))
        (base / "intake" / "ai_decisions.json").write_text(json.dumps(decisions, ensure_ascii=False), encoding="utf-8")
        r = _py(tree, "scripts/evidence_intake.py", "apply", cid, timeout=900)
        if r.returncode != 0:
            log.warning("document apply failed: %s", (r.stderr or "")[-300:])
            return {"step": "failed"}
        (base / "intake" / "ai_decisions.json").unlink(missing_ok=True)
        (base / "intake" / "pending_ai.json").unlink(missing_ok=True)   # samples are not kept
        out = _json(base / "intake" / "summary.json", {})
        return {**out, "read": len(decisions), "step": f"{len(decisions)} read by AI"}
    except (subprocess.TimeoutExpired, OSError) as e:
        log.warning("document intake skipped: %s", type(e).__name__)
        return {"step": "skipped"}


def _evidence_only(req: JobRequest, tree: Path, cid: str, key: bytes, aad: bytes, started: float, steps: dict, intake: dict) -> dict:
    """Files changed but no validated data that a check uses changed (new files held for review, unreadable, same content):
    only the document results go back - the findings and actions stay as they are."""
    base = f"companies/{cid}/"
    members = [base + "evidence/intake"] + [base + f for f in RESULT_FILES]
    out = crypto.encrypt(key, bundle.pack(tree, members), aad)
    put = httpx.put(req.result_url, content=out, headers={"Content-Type": "application/octet-stream"}, timeout=120)
    if put.status_code not in (200, 204):
        raise JobError(f"result upload failed (HTTP {put.status_code})")
    return {"job_id": req.job_id, "status": "ok", "steps": steps, "summary": {**_summary(tree, cid, None, 0), **_docs(intake)},
            "seconds": round(time.time() - started, 1), "result_bytes": len(out)}


def _docs(intake: dict) -> dict:
    """Counts only, for the run summary."""
    return {f"documents_{k}": int(intake.get(k) or 0) for k in ("accepted", "review", "held", "unsupported", "pending", "read")} if "files" in intake else {}


def _connections(tree: Path, cid: str) -> str:
    """Which third-party connections would complete this company's analysis (config/connectors.yaml). Never fatal."""
    try:
        p = _py(tree, "scripts/connector_suggest.py", cid, timeout=300)
    except subprocess.TimeoutExpired:
        return "timeout"
    if p.returncode != 0:
        log.warning("connector suggestions failed: %s", (p.stderr or "")[-300:])
        return "failed"
    return "ok"


def _suggestions(tree: Path, cid: str) -> list[dict]:
    """Counts only (no names, no amounts) - the full reasons stay on the PC (companies/<id>/connectors/suggestions.json)."""
    res = _json(tree / "companies" / cid / "connectors" / "suggestions.json", {})
    out = []
    for s in res.get("suggestions", [])[:10]:
        sig = s.get("signals") or {}
        out.append({"connector": str(s.get("connector", ""))[:40], "strength": s.get("strength", ""), "vouchers": int(sig.get("vouchers", 0) or 0),
                    "months_without_gstr2b": len(sig.get("months_without_gstr2b") or []),
                    "use_cases": [u for u in (s.get("use_cases") or []) if isinstance(u, str)][:20],
                    "blocked_use_cases": [u for u in (s.get("blocked_use_cases") or []) if isinstance(u, str)][:20]})
    return out


def _summary(tree: Path, cid: str, rv, owner_applied: int) -> dict:
    """Counts only: no party names, no amounts. This is all the server keeps."""
    base = tree / "companies" / cid
    ucs = _json(base / "findings" / "uc_status.json", {}).get("use_cases", {})
    uc = {k: (v or {}).get("status", "") for k, v in ucs.items() if isinstance(v, dict)}
    st = _json(base / "review" / "review_state.json", {})
    prepared = _json(base / "actions" / "prepared_actions.json", {}).get("prepared", {})
    try:
        n = sum(1 for _ in open(base / "findings" / "findings_latest.csv", encoding="utf-8")) - 1
    except OSError:
        n = 0
    return {"findings": max(n, 0), "kept": sum(1 for d in st.values() if d.get("decision") == "keep"),
            "dropped": sum(1 for d in st.values() if d.get("decision") == "drop"),
            "needs_owner": len(rv.needs_owner) if rv else 0, "unreviewed": len(rv.unreviewed) if rv else 0,
            "owner_decisions_applied": owner_applied, "actions_prepared": len(prepared), "use_cases": uc, **_actionable(base, prepared)}


def _actionable(base: Path, prepared: dict) -> dict:
    """What the dashboard tiles show: the actionable items after review and de-duplication (counts only), from the
    end-of-day figures the engine just wrote (history/daily) and the actions on the PC."""
    days = sorted((base / "history" / "daily").glob("*.json"))
    snap = _json(days[-1], {}) if days else {}
    acts = _json(base / "actions" / "actions.json", {}).get("actions", [])
    done = {a.get("finding_id") for a in acts if a.get("executed_at") or a.get("status") == "Closed"}
    if not snap:
        return {}
    fu = snap.get("followups", {}) or {}
    return {"open": int((snap.get("findings") or {}).get("open", 0)), "closed": int((snap.get("actions") or {}).get("closed", 0)),
            "to_approve": sum(1 for f in prepared if f not in done) + int(fu.get("drafts_waiting", 0))}
