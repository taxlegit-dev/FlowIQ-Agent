"""Answers the FlowIQ web app's requests from the data on this PC. The web app never stores these answers; the agent is
the system of record for findings, actions, approvals and reports."""
from __future__ import annotations

import base64
import csv
import datetime as dt
import json
import re
import time
from pathlib import Path

from . import company_rules, local, paths, workspace
from .tally import TallyEndpoint

EMAIL_RE = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[A-Za-z]{2,}$")
MAX_ROWS = 1000
MAX_FILE_B64 = 3 * 1024 * 1024


class RelayError(Exception):
    pass


def _j(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _csv(p: Path) -> list[dict]:
    if not p.exists():
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _cdir(params: dict, allowed: set[str]) -> tuple[str, Path]:
    cid = str(params.get("company_key", ""))
    if cid not in allowed:
        raise RelayError("this company is not set up on this agent")
    return cid, workspace.company_dir(cid)


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def overview(cid: str, base: Path) -> dict:
    st = _j(base / "review" / "review_state.json", {})
    acts = _j(base / "actions" / "actions.json", {}).get("actions", [])
    status: dict[str, int] = {}
    for a in acts:
        status[a.get("status", "Ready")] = status.get(a.get("status", "Ready"), 0) + 1
    return {"findings": len(_csv(base / "findings" / "findings_latest.csv")),
            "use_cases": _j(base / "findings" / "uc_status.json", {}).get("use_cases", {}),
            "review": {"kept": sum(d.get("decision") == "keep" for d in st.values()),
                       "dropped": sum(d.get("decision") == "drop" for d in st.values()),
                       "needs_owner": len(_j(base / "review" / "needs_owner.json", {}).get("items", []))},
            "actions": status, "outcomes": _j(base / "outcomes" / "outcomes.json", {}).get("total", {}),
            "inventory": _j(base / "state" / "data_inventory.json", {}).get("use_cases", {}),
            "profile_review": _j(base / "profile" / "review.json", None),
            "last_sync": _j(base / "state" / "sync_state.json", {}).get("last_good_run_id")}


def findings(base: Path) -> dict:
    st = _j(base / "review" / "review_state.json", {})
    held = {x["finding_id"]: x for x in _j(base / "review" / "needs_owner.json", {}).get("items", [])}
    rows = []
    for f in _csv(base / "findings" / "findings_latest.csv")[:MAX_ROWS]:
        d, fid = st.get(f["finding_id"], {}), f["finding_id"]
        rows.append({k: f.get(k, "") for k in ("finding_id", "use_case", "severity", "title", "party", "amount_at_stake",
                                                 "recommended_action", "evidence_summary")}
                    | {"review": d.get("decision") or ("needs_owner" if fid in held else "pending"),
                       "review_reason": d.get("reason") or held.get(fid, {}).get("reason", ""), "reviewed_by": d.get("by", "")})
    return {"rows": rows, "rule_suggestions": _j(base / "review" / "needs_owner.json", {}).get("rule_suggestions", [])}


def actions(base: Path) -> dict:
    prep = _j(base / "actions" / "prepared_actions.json", {}).get("prepared", {})
    state = {a["finding_id"]: a for a in _j(base / "actions" / "db_export.json", {}).get("actions", [])}
    state |= {a["finding_id"]: a for a in _j(base / "actions" / "actions.json", {}).get("actions", []) if a.get("status") == "Closed"}
    out = []
    for fid, p in list(prep.items())[:300]:
        a = p.get("action") or {}
        s = state.get(fid, {})
        out.append({"finding_id": fid, "type": a.get("type"), "subject": a.get("subject", ""), "body": a.get("body", ""),
                    "recipients": [{k: r.get(k, "") for k in ("name", "address", "status", "role")} for r in a.get("recipients", [])],
                    "needs_info": a.get("needs_info", ""), "status": s.get("status", "Ready"), "whatsapp": s.get("whatsapp"),
                    "tally_result": s.get("tally_result")})
    return {"actions": out}


def workspace_view(cid: str, base: Path) -> dict:
    """Everything one company page shows, in one trip to the PC: the overview, every finding with its review outcome
    (and FlowIQ's suggestion for the ones that need the owner), every prepared action with its reason and checks, and the
    owner's decisions still waiting for the next re-check. Read-only."""
    st = _j(base / "review" / "review_state.json", {})
    no = _j(base / "review" / "needs_owner.json", {})
    held = {x["finding_id"]: x for x in no.get("items", [])}
    owner = {d["finding_id"]: d for d in _j(base / "review" / "owner_decisions.json", []) if d.get("finding_id")}
    F = _csv(base / "findings" / "findings_latest.csv")
    rows = []
    for f in F[:MAX_ROWS]:
        fid = f["finding_id"]; d = st.get(fid, {}); hx = held.get(fid, {})
        review = d.get("decision") or ("needs_owner" if fid in held else "pending")
        rows.append({k: f.get(k, "") for k in ("finding_id", "use_case", "severity", "title", "party", "amount_at_stake", "expected_impact",
                                                 "recommended_action", "evidence_summary", "voucher_refs", "root_cause_hypothesis", "first_seen")}
                    | {"review": review, "review_reason": d.get("reason") or hx.get("reason", ""), "reviewed_by": d.get("by", ""),
                       "reviewed_at": d.get("at", ""), "ai_suggestion": hx.get("decision", ""), "confidence": hx.get("confidence"),
                       "owner_pending": owner.get(fid, {}).get("decision", "")})
    prep = _j(base / "actions" / "prepared_actions.json", {}).get("prepared", {})
    verified = {a["finding_id"]: a for a in _j(base / "actions" / "actions.json", {}).get("actions", []) if a.get("finding_id")}
    hub = {a["finding_id"]: a for a in _j(base / "actions" / "db_export.json", {}).get("actions", []) if a.get("finding_id")}
    state = {}
    for fid in set(verified) | set(hub):          # Tally-verified state, with what was done in the Action Hub since the last run
        v, h = verified.get(fid, {}), hub.get(fid, {})
        state[fid] = v if v.get("status") == "Closed" else dict(v, **{k: x for k, x in h.items() if x not in (None, "")})
    fby = {f["finding_id"]: f for f in F}
    acts = []
    # every prepared action, plus closed ones whose issue is no longer in Tally (they still count in the Impact report)
    closed_only = {fid: {"action": {"type": v.get("type"), "subject": v.get("subject", "")}, "reason": v.get("closed_reason", "")}
                   for fid, v in verified.items() if v.get("status") == "Closed" and fid not in prep}
    for fid, p in list(prep.items())[:400] + list(closed_only.items())[:400]:
        a = p.get("action") or {}; s_ = state.get(fid, {}); f = fby.get(fid, {}) or {k: s_.get(k, "") for k in ("use_case", "severity", "party", "title")}
        acts.append({"finding_id": fid, "type": a.get("type"), "line": p.get("line", ""), "reason": p.get("reason", ""),
                     "subject": a.get("subject", ""), "body": a.get("body", ""), "table": a.get("table"),
                     "recipients": [{k: r.get(k, "") for k in ("name", "address", "status", "role", "kind")} for r in a.get("recipients", [])],
                     "cc": [{k: r.get(k, "") for k in ("name", "address", "status", "role", "kind")} for r in a.get("cc", [])],
                     "needs_info": a.get("needs_info", ""), "after": a.get("after", ""), "closure": a.get("closure", ""),
                     "automation": a.get("automation", ""), "decision_options": a.get("decision_options", []),
                     "investigation": p.get("investigation", [])[:12], "evidence": {k: (p.get("evidence") or {}).get(k) for k in ("state", "label")},
                     "review": p.get("review"), "status": s_.get("status", "Ready"), "executed_at": s_.get("executed_at", ""),
                     "delivery": s_.get("delivery", ""),
                     "closed_on": s_.get("closed_on", ""), "closed_reason": s_.get("closed_reason", ""), "realised": s_.get("realised", 0),
                     "whatsapp": s_.get("whatsapp"), "tally_result": s_.get("tally_result"),
                     "use_case": f.get("use_case", ""), "severity": f.get("severity", ""), "party": f.get("party", ""),
                     "title": f.get("title", "") or s_.get("title", "") or s_.get("subject", ""), "amount_at_stake": f.get("amount_at_stake", "") or s_.get("amount", ""),
                     "expected_impact": f.get("expected_impact", "") or s_.get("expected_impact", ""), "first_seen": f.get("first_seen", ""),
                     "amount_sent": s_.get("amount", "") if s_.get("executed_at") else "", "realised_so_far": s_.get("realised_so_far", 0),
                     "realised_log": (s_.get("realised_log") or [])[-30:], "proof": str(s_.get("proof", ""))[:300],
                     "type_label": a.get("type_label", ""), "sent_to": s_.get("sent_to", []),
                     "check": bool((st.get(fid) or {}).get("check")), "check_reason": (st.get(fid) or {}).get("reason", "") if (st.get(fid) or {}).get("check") else "",
                     "dismissed": owner.get(fid, {}).get("decision") == "drop", "current": fid in fby})
    comm = _j(base / "comms" / "comm_log.json", {}).get("actions", {})
    for a in acts:
        a["comm"] = _comm_view(comm.get(a["finding_id"]))
    daily = []                                     # the end-of-day figures the Impact report compares (newest 400 days)
    days = sorted((base / "history" / "daily").glob("*.json"))[-400:]
    for i, f in enumerate(days):
        d = _j(f, {})
        if d.get("date"):
            t = (d.get("today") or {}) if i >= len(days) - 120 else {}     # events for the last 120 days; figures for all
            daily.append({k: d.get(k) for k in ("date", "books_as_of", "position", "receivables", "payables", "findings", "actions", "followups")}
                         | {"today": {"events": (t.get("events") or [])[:80], "tally": (t.get("tally") or [])[:80]}})
    sync = _j(base / "state" / "sync_state.json", {})
    return {"overview": overview(cid, base), "findings": rows, "rule_suggestions": no.get("rule_suggestions", []),
            "actions": acts, "owner_pending": list(owner.values()), "team": team_get(cid)["roles"], "reporting_date_basis": team_get(cid)["reporting_date"],
            "figures": _j(base / "outcomes" / "overview.json", {}), "daily": daily, "documents": documents_view(base),
            "sales_pipeline": _j(base / "reports" / "sales_pipeline.json", None),
            "sync": {"last_good_run_id": sync.get("last_good_run_id"), "last_success": sync.get("last_good_sync"), "as_of": no.get("as_of"),
                     "books_as_of": sync.get("books_as_of"), "latest_voucher_date": sync.get("latest_voucher_date")}}


COMM_KEYS = ("group", "group_name", "state", "state_label", "next_date", "next_action", "reminders_sent", "max_reminders",
             "messages_sent", "replied", "escalated", "first_sent", "last_contact", "bounced")


def _comm_view(c: dict | None) -> dict | None:
    """The follow-up state of one action, its next step and the full communication history (newest last)."""
    if not c:
        return None
    out = {k: c.get(k) for k in COMM_KEYS}
    lr = c.get("last_reply") or None
    out["last_reply"] = {k: lr.get(k) for k in ("at", "type", "label", "text", "promise_date", "promise_amount")} if lr else None
    d = c.get("draft") or None
    out["draft"] = ({k: d.get(k) for k in ("stage", "step", "kind", "tone", "due", "to", "cc", "subject", "body", "channel", "missing")}
                    | {"whatsapp": bool(d.get("whatsapp"))}) if d else None
    out["events"] = [{k: e.get(k) for k in ("at", "kind", "dir", "step", "tone", "to", "cc", "subject", "body", "status", "by", "text",
                                             "label", "type", "from", "channel", "amount", "promise_date")} for e in (c.get("events") or [])[-60:]]
    return out


ROLES = {"finance_head": "Finance head", "accountant": "Accountant", "accounts_payable": "Accounts payable",
         "accounts_receivable": "Accounts receivable", "credit_controller": "Credit controller", "sales_owner": "Sales owner",
         "sales_head": "Sales head", "purchase_head": "Purchase head", "production_head": "Production head",
         "warehouse": "Warehouse in-charge", "tax_manager": "Tax manager", "management": "Management"}


def _settings_path(cid: str) -> Path:
    return paths.WORKSPACE / "config" / "companies" / cid / "settings.json"


def team_get(cid: str) -> dict:
    """The company's own team (name and email per role). Internal actions, copies and escalations go to these people."""
    st = _j(_settings_path(cid), {}) or {}
    roles = st.get("roles") or {}
    return {"roles": [{"role": k, "label": v, "name": str((roles.get(k) or {}).get("name", "")), "email": str((roles.get(k) or {}).get("email", ""))}
                      for k, v in ROLES.items()],
            "reporting_date": str(st.get("reporting_date") or "sync_date")}


def team_put(cid: str, params: dict) -> dict:
    rows = params.get("roles") or []
    if not isinstance(rows, list) or len(rows) > 50:
        raise RelayError("send the team as a list of roles")
    roles = {}
    for r in rows:
        k, name, email = str(r.get("role", "")), str(r.get("name", "")).strip()[:120], str(r.get("email", "")).strip()[:200]
        if k not in ROLES:
            raise RelayError(f"unknown role {k}")
        if email and not EMAIL_RE.match(email):
            raise RelayError(f"{ROLES[k]}: that email address is not valid")
        if name or email:
            roles[k] = {"name": name or ROLES[k], "email": email}
    p = _settings_path(cid)
    cur = _j(p, {}) or {}
    cur["roles"] = roles                                    # only these settings change; others in the file are kept
    rd = str(params.get("reporting_date") or "").strip()
    if rd:
        if rd not in ("sync_date", "latest_voucher", "today") and not re.match(r"^\d{4}-\d{2}-\d{2}$", rd):
            raise RelayError("reporting date: choose the sync date, the latest voucher date, today or a fixed date")
        cur["reporting_date"] = rd
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"saved": True, **team_get(cid)}


REPLY_TYPE = {"promise_to_pay": "promise", "remittance": "paid", "pod": "query", "other": "query"}


def _feed_reply(base: Path, params: dict) -> None:
    """Replies feed the follow-up engine (comms/replies_feed.json): a reply pauses, moves or stops the reminders."""
    p = base / "comms" / "replies_feed.json"
    feed = _j(p, {"replies": []})
    t = str(params.get("type", ""))
    t = REPLY_TYPE.get(t, t) if t not in ("paid", "part_paid", "promise", "dispute", "query", "acknowledged", "out_of_office") else t
    feed.setdefault("replies", []).append({
        "finding_id": str(params.get("finding_id", "")), "at": str(params.get("at") or params.get("date") or _now()),
        "from": str(params.get("from", ""))[:200], "channel": "email", "type": t, "text": str(params.get("summary", ""))[:300],
        "promise_date": str(params.get("promised_date") or "") or None, "promise_amount": params.get("promised_amount") or None})
    feed["replies"] = feed["replies"][-5000:]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(feed, ensure_ascii=False), encoding="utf-8")


def _comm(base: Path, fid: str) -> tuple[Path, dict, dict | None]:
    p = base / "comms" / "comm_log.json"
    log = _j(p, {"actions": {}})
    return p, log, (log.get("actions") or {}).get(fid)


def decide(base: Path, params: dict) -> dict:
    fid, dec, why = str(params.get("finding_id", "")), params.get("decision"), str(params.get("reason", "")).strip()
    if dec not in ("keep", "drop") or len(why) < 12:
        raise RelayError("choose keep or drop and give a specific reason (at least 12 characters)")
    if fid not in {f["finding_id"] for f in _csv(base / "findings" / "findings_latest.csv")}:
        raise RelayError("that issue is no longer current")
    sent = next((a for a in _j(base / "actions" / "db_export.json", {}).get("actions", []) if a.get("finding_id") == fid), {})
    if dec == "drop" and sent.get("status") in ("Waiting for Tally confirmation", "Closed", "Approved - posting to Tally"):
        raise RelayError("this action was already sent; it closes by itself when Tally shows the result")
    p = base / "review" / "owner_decisions.json"
    cur = [d for d in _j(p, []) if d.get("finding_id") != fid]
    cur.append({"finding_id": fid, "decision": dec, "reason": why[:400], "by": str(params.get("by", "owner"))[:120], "at": _now()})
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
    return {"saved": True, "applies_at_next_run": False}


def _doc(base: Path, cid: str, fid: str) -> tuple[Path, dict, dict]:
    p = base / "actions" / "db_export.json"
    exp = _j(p, {"actions": [], "responses": []})
    doc = next((a for a in exp["actions"] if a.get("finding_id") == fid), None)
    if doc is None:
        doc = {"finding_id": fid, "company": cid, "status": "Ready", "audit": []}
        exp["actions"].append(doc)
    return p, exp, doc


def approve(cid: str, base: Path, params: dict, ep: TallyEndpoint | None) -> dict:
    """Owner approved an action in the web app. Email / WhatsApp: return the exact message for FlowIQ to send.
    Tally entry: queue and post it here through the existing write-back (only for companies switched on)."""
    fid, channel, by = str(params.get("finding_id", "")), params.get("channel"), str(params.get("by", "owner"))[:120]
    prep = _j(base / "actions" / "prepared_actions.json", {}).get("prepared", {}).get(fid)
    if not prep:
        raise RelayError("this action is not ready (it may have been closed or not reviewed yet)")
    a = prep.get("action") or {}
    p, exp, doc = _doc(base, cid, fid)
    bounced = bool(re.match(r"(?i)(bounced|blocked|marked as spam|not delivered)", str(doc.get("delivery") or "")))
    if doc.get("status") in ("Closed", "Waiting for Tally confirmation") and channel == "email" and not (bounced and doc.get("status") != "Closed"):
        raise RelayError("this action was already sent")
    if channel == "email":
        to = [r["address"] for r in a.get("recipients", []) if EMAIL_RE.match(r.get("address") or "")]
        if not to:
            raise RelayError("no email address on file for this party: add it to the contact sheet or Tally, then approve")
        cc = [r for r in (x.get("address") for x in a.get("cc", [])) if r and EMAIL_RE.match(r)]
        subject = str(params.get("subject") or a.get("subject", ""))[:250]
        body = str(params.get("body") or a.get("body", ""))[:20000]
        return {"deliver": {"channel": "email", "finding_id": fid, "to": to[:10], "cc": cc[:10], "subject": subject, "body": body}}
    if channel == "followup":
        _, _, c = _comm(base, fid)
        d = (c or {}).get("draft")
        if not c or c.get("state") != "draft_ready" or not d:
            raise RelayError("no follow-up is waiting for approval on this action (it may have been sent or the reply changed it)")
        step = d.get("step")
        if any(str(f.get("step")) == str(step) and f.get("status") != "Not sent" for f in doc.get("followups") or []):
            raise RelayError("this follow-up was already sent; the next step appears after the re-check")
        to = [t["address"] for t in d.get("to") or [] if EMAIL_RE.match(t.get("address") or "")]
        if not to:
            who = ", ".join(t.get("name") or t.get("role", "") for t in d.get("to") or [])
            raise RelayError(f"no email address on file for {who or 'the recipient'}: add it (party: Tally or the contact sheet; your team: Company settings > Your team)")
        cc = [t["address"] for t in d.get("cc") or [] if EMAIL_RE.match(t.get("address") or "")]
        out = {"channel": "email", "finding_id": fid, "to": to[:10], "cc": cc[:10], "step": step, "stage": d.get("stage"), "tone": d.get("tone", ""),
               "subject": str(params.get("subject") or d.get("subject", ""))[:250], "body": str(params.get("body") or d.get("body", ""))[:20000],
               "edited": bool(params.get("subject") and params["subject"] != d.get("subject")) or bool(params.get("body") and params["body"] != d.get("body"))}
        if d.get("channel") == "email+whatsapp":
            wa = workspace.legacy_module("whatsapp_send")
            job = next((r for r in wa.reminders(cid, only=[fid]) if not r.get("skip")), None)
            mobile = wa.digits10(wa.contact_mobile(cid, job["party"])) if job else ""
            if job and mobile:
                out["whatsapp"] = {"mobile": mobile, "params": job["params"], "party": job["party"]}
        return {"deliver": out}
    if channel == "whatsapp":
        wa = workspace.legacy_module("whatsapp_send")
        job = next((r for r in wa.reminders(cid, only=[fid]) if not r.get("skip")), None)
        if not job:
            raise RelayError("WhatsApp reminders apply to kept overdue-receivable findings with open bills only")
        if wa.sent_recently(cid, fid):
            raise RelayError("a WhatsApp reminder was sent for this finding in the last 3 days")
        mobile = wa.digits10(wa.contact_mobile(cid, job["party"]))
        if not mobile:
            raise RelayError("no mobile number on file for this customer")
        return {"deliver": {"channel": "whatsapp", "finding_id": fid, "mobile": mobile, "params": job["params"], "party": job["party"]}}
    if channel == "tally":
        if ep is None:
            raise RelayError("Tally is not connected on this agent")
        tw = params.get("tally") or {}
        doc.update(status="Approved - posting to Tally", company=cid,
                   tally_write={"op": tw.get("op"), "params": tw.get("params") or {}, "approved_by": by, "approved_at": _now()})
        exp_dir = paths.WORKSPACE / "inbox" / "tally_export"
        exp_dir.mkdir(parents=True, exist_ok=True)
        (exp_dir / f"{re.sub(r'[^A-Za-z0-9_-]', '_', fid)}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        q = workspace.run_script(["scripts/tally_write.py", "queue", "inbox/tally_export", "--companies", cid], ep.env(), timeout=180)
        res = _last_json(q.stdout) or []
        line = next((r for r in res if r.get("finding_id") == fid), {"result": "rejected: could not queue"})
        if str(line.get("result", "")).startswith("rejected"):
            doc.update(status="Ready", tally_result={"status": "Failed", "detail": line["result"][10:], "at": _now()})
        else:
            workspace.run_script(["scripts/tally_write.py", "process"], ep.env(), timeout=600)
            r = next((x for x in _last_json(workspace.run_script(["scripts/tally_write.py", "results"], timeout=60).stdout) or []
                      if x.get("finding_id") == fid), None)
            if r:
                doc.update(status="Closed" if r["status"] == "Posted" else "Ready",
                           tally_result={"status": r["status"], "detail": r.get("detail", ""), "at": _now()})
                workspace.run_script(["scripts/tally_write.py", "ack", r["id"]], timeout=60)
        doc.setdefault("audit", []).append({"at": _now(), "by": by, "note": f"Tally entry: {(doc.get('tally_result') or {}).get('status', 'queued')}"})
        p.write_text(json.dumps(exp, ensure_ascii=False), encoding="utf-8")
        for f in exp_dir.glob("*.json"):
            f.unlink(missing_ok=True)
        return {"status": doc["status"], "tally_result": doc.get("tally_result")}
    raise RelayError("unknown channel")


def mark_sent(cid: str, base: Path, params: dict) -> dict:
    """FlowIQ sent an approved message: record it exactly as the existing Action Hub did."""
    fid, channel, ok = str(params.get("finding_id", "")), params.get("channel"), bool(params.get("ok"))
    by, ref = str(params.get("by", "owner"))[:120], str(params.get("provider_id", ""))[:120]
    p, exp, doc = _doc(base, cid, fid)
    if channel == "email":
        if ok:   # what was sent, to whom and when: the follow-ups, the closure check ("since the action") and the reports read this
            at = _now()
            doc.update(status="Waiting for Tally confirmation", approved_by=by, approved_at=at, executed_at=at, sent_ref=ref, channel="email",
                       sent_to=[str(x)[:200] for x in params.get("to") or []][:10], cc=[str(x)[:200] for x in params.get("cc") or []][:10],
                       subject=str(params.get("subject", ""))[:250], body_sent=str(params.get("body", ""))[:20000], delivery="Sent")
        doc.setdefault("audit", []).append({"at": _now(), "by": by, "note": "Email sent (Brevo)" if ok else f"Email not sent: {params.get('error', '')[:200]}"})
    elif channel == "followup":
        at = _now()
        rec = {"step": params.get("step"), "stage": params.get("stage"), "tone": str(params.get("tone", ""))[:80], "approved_at": at, "approved_by": by,
               "at": at, "channel": "email+whatsapp" if params.get("whatsapp_ok") is not None else "email",
               "to": [str(x)[:200] for x in params.get("to") or []][:10], "cc": [str(x)[:200] for x in params.get("cc") or []][:10],
               "subject": str(params.get("subject", ""))[:250], "body": str(params.get("body", ""))[:20000],
               "status": "Sent" if ok else "Not sent", "delivery": "Sent" if ok else f"Not sent: {str(params.get('error', ''))[:200]}",
               "provider_id": ref, "edited": bool(params.get("edited"))}
        if params.get("whatsapp_ok") is not None:
            rec.update(whatsapp_status="Sent" if params.get("whatsapp_ok") else "Failed", whatsapp_at=at,
                       whatsapp_to=[str(params.get("mobile_masked", ""))], whatsapp_text="WhatsApp reminder (approved template)")
        if ok:
            doc.setdefault("followups", []).append(rec)
            cp, log, c = _comm(base, fid)
            if c is not None:                       # shown at once; the re-check works out the next step from the rules
                c.setdefault("events", []).append({"at": at[:16], "kind": "escalation" if rec["step"] == "escalation" else "email", "dir": "out",
                                                   "step": rec["step"], "tone": rec["tone"], "to": rec["to"], "cc": rec["cc"],
                                                   "subject": rec["subject"], "body": rec["body"], "status": "Sent"})
                c.update(state="sent", state_label=f"{'Escalation' if rec['step'] == 'escalation' else 'Reminder ' + str(rec['step'])} sent - next step after the re-check",
                         draft=None, next_action="FlowIQ works out the next step from the follow-up rules")
                cp.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
        doc.setdefault("audit", []).append({"at": at, "by": by, "note": (f"Follow-up sent ({rec['tone']}) to {', '.join(rec['to'])}" if ok
                                                                         else f"Follow-up not sent: {str(params.get('error', ''))[:200]}")})
    elif channel == "whatsapp":
        doc["whatsapp"] = {"status": "Sent" if ok else "Failed", "detail": ref or params.get("error", ""), "at": _now(), "approved_by": by}
        doc.setdefault("audit", []).append({"at": _now(), "by": by, "note": f"WhatsApp reminder: {doc['whatsapp']['status']}"})
        wa = workspace.legacy_module("whatsapp_send")
        wa.append_log(cid, {"at": _now(), "company": cid, "finding_id": fid, "party": params.get("party", ""), "to": [params.get("mobile_masked", "")],
                            "mode": "live", "template": "payment_reminder", "status": doc["whatsapp"]["status"], "detail": ref,
                            "queued_at": _now(), "queued_by": by})
    else:
        raise RelayError("unknown channel")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(exp, ensure_ascii=False), encoding="utf-8")
    return {"recorded": True}


def delivery_status(cid: str, base: Path, params: dict) -> dict:
    """The email provider's status for one message (delivered, opened, bounced...): kept on the action - the first message
    (step 0) or the follow-up step - so the history shows it and a bounce stops the reminders."""
    fid, step, status = str(params.get("finding_id", "")), str(params.get("step", "0")), str(params.get("status", ""))[:80]
    if not fid or not status:
        raise RelayError("missing finding or status")
    p, exp, doc = _doc(base, cid, fid)
    at = str(params.get("at") or _now())[:40]
    if step in ("", "0"):
        doc.update(delivery=status, delivery_at=at)
    else:
        f = next((x for x in reversed(doc.get("followups") or []) if str(x.get("step")) == step), None)
        if f is None:
            raise RelayError("that follow-up is not recorded on this PC")
        f.update(delivery=status, delivery_at=at)
    doc.setdefault("audit", []).append({"at": at, "by": "Email provider", "note": f"{'First message' if step in ('', '0') else 'Follow-up ' + step}: {status}"})
    p.write_text(json.dumps(exp, ensure_ascii=False), encoding="utf-8")
    return {"recorded": True}


def add_reply(base: Path, params: dict) -> dict:
    """A classified reply (from FlowIQ's inbound mailbox) for one finding: the party comes from this PC's own findings."""
    fid = str(params.get("finding_id", ""))
    party = next((f.get("party", "") for f in _csv(base / "findings" / "findings_latest.csv") if f.get("finding_id") == fid), "")
    if not party:
        raise RelayError("the finding this reply answers is no longer current")
    params = {**params, "party": party}
    p = base / "evidence" / "replies.csv"
    cols = ["party", "date", "type", "summary", "promised_amount", "promised_date", "source"]
    new = not p.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        if new:
            w.writeheader()
        legacy_type = {"promise": "promise_to_pay", "paid": "remittance", "part_paid": "remittance"}.get(str(params.get("type", "")), params.get("type", ""))
        w.writerow({**{k: str(params.get(k, ""))[:300] for k in cols}, "type": str(legacy_type)[:40], "source": "REAL"})
    _feed_reply(base, params)
    return {"recorded": True}


def reports(base: Path) -> dict:
    root = base / "reports"
    files = [{"path": f.relative_to(root).as_posix(), "bytes": f.stat().st_size,
              "modified": dt.datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds")}
             for f in sorted(root.rglob("*")) if f.is_file()] if root.exists() else []
    return {"files": files[-200:]}


def report_file(base: Path, rel: str) -> dict:
    root = (base / "reports").resolve()
    f = (root / rel).resolve()
    if not str(f).startswith(str(root)) or not f.is_file():
        raise RelayError("report not found")
    if f.stat().st_size > MAX_FILE_B64:
        raise RelayError("this report is larger than 3 MB: open it from the FlowIQ folder on the PC")
    return {"name": f.name, "b64": base64.b64encode(f.read_bytes()).decode()}


def _last_json(text: str):
    try:
        return json.loads(text[text.index("["):]) if "[" in text else None
    except ValueError:
        return None


def documents_view(base: Path) -> dict:
    """The owner's folders as FlowIQ read them: per folder, what is in use / to check / held; the files and rows to check."""
    reg = _j(base / "evidence" / "_sources" / "sources.json", {}).get("sources", [])
    summ = _j(base / "evidence" / "intake" / "summary.json", {})
    rv = _j(base / "evidence" / "intake" / "review.json", {})
    per = summ.get("sources", {})
    return {"processed_at": summ.get("processed_at", ""), "totals": {k: summ.get(k, 0) for k in ("files", "accepted", "review", "held", "unsupported", "pending", "ignored")},
            "sources": [{"id": x.get("id"), "label": x.get("label"), "path": x.get("path"), "status": x.get("status"), "copied": x.get("files", 0),
                         "last_copied": x.get("last_copied", ""), **per.get(x.get("id"), {})} for x in reg],
            "items": rv.get("items", [])[:300], "flagged_rows": rv.get("flagged_rows", [])[:200], "types": rv.get("types", {}),
            "overrides": _j(base / "evidence" / "intake" / "overrides.json", {})}


def document_decide(base: Path, params: dict, by: str) -> dict:
    """The owner confirms what a file is, corrects it, or leaves it out. Kept on this PC; the next evidence run applies it."""
    sha = str(params.get("sha", ""))
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise RelayError("unknown file")
    files = _j(base / "evidence" / "intake" / "files.json", {}).get("files", {})
    if sha not in files:
        raise RelayError("that file is no longer in the folders")
    types = _j(base / "evidence" / "intake" / "review.json", {}).get("types", {})
    d = str(params.get("decision", ""))
    t = files[sha].get("type", "") if d == "confirm" else str(params.get("type", "")) if d == "type" else "ignore" if d == "ignore" else None
    if t is None or (t != "ignore" and t not in types):
        raise RelayError("choose one of FlowIQ's document types")
    per = str(params.get("period", "") or files[sha].get("period", ""))
    if per and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", per):
        raise RelayError("period must be YYYY-MM")
    p = base / "evidence" / "intake" / "overrides.json"
    o = _j(p, {})
    o[sha] = {"type": t, "period": per, "by": by[:80], "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(o, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"saved": True, "type": t}


def handle(kind: str, params: dict, allowed: set[str], ep: TallyEndpoint | None) -> dict:
    cid, base = _cdir(params, allowed)
    if kind == "overview":
        return overview(cid, base)
    if kind == "findings":
        return findings(base)
    if kind == "workspace":
        return workspace_view(cid, base)
    if kind == "actions":
        return actions(base)
    if kind == "decide":
        out = decide(base, params)
        local.changed(cid, "decision")
        return out
    if kind == "approve":
        return approve(cid, base, params, ep)
    if kind == "mark_sent":
        out = mark_sent(cid, base, params)
        local.refresh(cid, "sent")                 # next follow-up step from the rules, within seconds
        return out
    if kind == "delivery_status":
        out = delivery_status(cid, base, params)
        local.refresh(cid, "delivery")
        return out
    if kind == "add_reply":
        out = add_reply(base, params)
        local.refresh(cid, "reply")
        return out
    if kind == "reports":
        return reports(base)
    if kind == "rules_get":
        return company_rules.get(cid, base / "profile" / "profile.json")
    if kind == "rules_put":
        try:
            return company_rules.put(cid, str(params.get("rules_yaml", "")), str(params.get("base_sha", "")),
                                     list(params.get("changes") or []), str(params.get("by", "owner")))
        except company_rules.RulesFileError as e:
            raise RelayError(str(e)) from None
    if kind == "team_get":
        return team_get(cid)
    if kind == "team_put":
        return team_put(cid, params)
    if kind == "document_decide":
        out = document_decide(base, params, str(params.get("by", "owner")))
        local.changed(cid, "document")
        return out
    if kind == "report_file":
        return report_file(base, str(params.get("path", "")))
    raise RelayError("unknown request")
