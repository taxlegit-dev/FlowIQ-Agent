"""finding_review.py - the mandatory Claude Cowork review of every new finding, before it can reach the Action Hub.

The scripts detect; Claude reviews; the owner approves. A finding goes to the Action Hub ONLY after Claude has looked at it
(the vouchers, narrations, terms, party details and any documents) and recorded KEEP or DROP with a reason. Unreviewed
findings are held back by action_engine.py, the dashboard and the MIS - nothing unreviewed is ever shown as an action or
sent. Every decision is logged (review_log.csv, append-only) with who, when and why.

A decision stays valid while the finding is the same: same finding ID, same rule, and the amount within 25% of the amount
reviewed. A new finding, a different rule, or a material change in amount needs a fresh review.

Usage (device shell, from the install folder):
  python3 scripts/finding_review.py pending <company_id>            writes companies/<id>/review/pending_review.json (context for each finding)
  python3 scripts/finding_review.py record  <company_id> <file.json> records decisions: [{"finding_id", "decision": "keep"|"drop", "reason"}]
  python3 scripts/finding_review.py status  <company_id>            counts kept / dropped / awaiting review
"""
import json, os, re, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import cdir, read_csv, read_json, write_json, append_csv, fnum, now, company_ids

REVIEWER = "Claude Cowork"
AMOUNT_TOLERANCE = 0.25        # re-review when the amount moves more than this share of the reviewed amount
MIN_REASON = 12                # a reason must say something (characters)


def _state(cid):
    return read_json(cdir(cid, "review", "review_state.json"), {}) or {}


def _current(dec, f):
    """True when an earlier decision still covers this finding as it stands now."""
    if not dec: return False
    if str(dec.get("rule", "")) != str(f.get("rule_id_triggered", "")): return False
    a0, a1 = fnum(dec.get("amount")), fnum(f.get("amount_at_stake"))
    return abs(a1 - a0) <= max(1.0, AMOUNT_TOLERANCE * abs(a0))


def split(cid, F):
    """(kept, pending, dropped) DataFrames for the findings in F."""
    if F is None or F.empty: return F, F, F
    st = _state(cid); k, p, d = [], [], []
    for i, f in F.iterrows():
        dec = st.get(f["finding_id"])
        if not _current(dec, f): p.append(i)
        elif dec.get("decision") == "keep": k.append(i)
        else: d.append(i)
    return F.loc[k], F.loc[p], F.loc[d]


def kept(cid, F):
    """Only the findings Claude has reviewed and kept. Everything downstream (Action Hub, MIS, WhatsApp) uses this."""
    return split(cid, F)[0]


def summary(cid, F=None):
    """For the dashboard: what is waiting for review and what was dropped (with the reason)."""
    if F is None: F = read_csv(cdir(cid, "findings", "findings_latest.csv"))
    if F.empty: return {"kept": 0, "pending": [], "dropped": []}
    k, p, d = split(cid, F); st = _state(cid)
    row = lambda f: {"finding_id": f["finding_id"], "use_case": f["use_case"], "title": f["title"], "amount": fnum(f["amount_at_stake"])}
    return {"kept": int(len(k)), "pending": [row(f) for _, f in p.iterrows()],
            "dropped": [dict(row(f), reason=st[f["finding_id"]].get("reason", ""), at=st[f["finding_id"]].get("at", ""), by=st[f["finding_id"]].get("by", REVIEWER))
                        for _, f in d.iterrows()],
            "decisions": {fid: {"decision": v.get("decision"), "reason": v.get("reason"), "at": v.get("at"), "by": v.get("by", REVIEWER)}
                          for fid, v in st.items() if fid in set(k["finding_id"])}}


def _context(cid, F):
    """What Claude needs to judge each finding: the finding, its vouchers (with narrations) and the party's ledger details."""
    from run_usecases import load
    D = load(cid); v = D["vouchers"]; L = D["ledgers"].set_index("NAME") if "NAME" in D["ledgers"] else pd.DataFrame()
    L = L[~L.index.duplicated()] if not L.empty else L
    tb = D["trial_balance"].set_index("ledger")["closing"].map(fnum) if not D["trial_balance"].empty else pd.Series(dtype=float)
    out = []
    for _, f in F.iterrows():
        keys = [k for k in (re.search(r"keys=([^;]*)", str(f.get("extra", ""))) or [None, ""])[1].split("|") if k]
        refs = [x.strip() for x in re.split(r"[,|]", str(f.get("voucher_refs", ""))) if x.strip()]
        vv = v[v["voucher_key"].isin(keys)] if keys else v[v["VOUCHERNUMBER"].isin(refs) | v["REFERENCE"].isin(refs)]
        vch = [{"date": r.txn_date, "type": r.VOUCHERTYPENAME, "number": r.VOUCHERNUMBER, "reference": r.REFERENCE, "party": r.PARTYLEDGERNAME,
                "amount": fnum(r.total_debit), "narration": str(r.NARRATION or "")[:300], "cancelled": r.ISCANCELLED, "optional": r.ISOPTIONAL}
               for r in vv.head(12).itertuples()]
        p = str(f.get("party", "") or ""); lr = L.loc[p] if (not L.empty and p in L.index) else None
        party = {"name": p, "group": D["lp"].get(p, ""), "balance": round(-float(tb.get(p, 0.0)), 2) if p in tb.index else None,
                 "gstin": str(lr.get("PARTYGSTIN") or "") if lr is not None else "", "credit_period": str(lr.get("BILLCREDITPERIOD") or "") if lr is not None else "",
                 "credit_limit": str(lr.get("CREDITLIMIT") or "") if lr is not None else ""} if p else {}
        out.append({"finding_id": f["finding_id"], "use_case": f["use_case"], "severity": f["severity"], "title": f["title"],
                    "amount_at_stake": fnum(f["amount_at_stake"]), "expected_impact": fnum(f["expected_impact"]), "rule": f["rule_id_triggered"],
                    "why_flagged": f["root_cause_hypothesis"], "evidence": f["evidence_summary"], "recommended_action": f["recommended_action"],
                    "extra": str(f.get("extra", ""))[:600], "vouchers": vch, "party": party})
    return out


def pending(cid):
    F = read_csv(cdir(cid, "findings", "findings_latest.csv"))
    _, p, _ = split(cid, F)
    items = _context(cid, p) if not p.empty else []
    write_json(cdir(cid, "review", "pending_review.json"), {"as_of": now(), "company": cid, "count": len(items), "findings": items,
               "how": "For each finding decide KEEP (a real issue the owner should act on) or DROP (false positive / not actionable), with a specific reason. "
                      "Record with: python3 scripts/finding_review.py record <company> <decisions.json>"})
    print(f"{cid}: {len(items)} finding(s) awaiting Claude review -> companies/{cid}/review/pending_review.json")
    return items


def record(cid, path, by=REVIEWER):
    F = read_csv(cdir(cid, "findings", "findings_latest.csv")); idx = F.set_index("finding_id") if not F.empty else F
    data = json.load(open(path, encoding="utf-8")); data = data.get("decisions", data) if isinstance(data, dict) else data
    st = _state(cid); ok, bad = 0, []
    for d in data:
        fid = str(d.get("finding_id", "")).strip(); dec = str(d.get("decision", "")).strip().lower(); why = str(d.get("reason", "")).strip()
        if fid not in getattr(idx, "index", []): bad.append(f"{fid}: not a current finding"); continue
        if dec not in ("keep", "drop"): bad.append(f"{fid}: decision must be keep or drop"); continue
        if len(why) < MIN_REASON: bad.append(f"{fid}: a specific reason is required"); continue
        f = idx.loc[fid]
        st[fid] = {"decision": dec, "reason": why, "at": now(), "by": by, **({"check": True} if d.get("check") else {}), "rule": str(f["rule_id_triggered"]), "amount": fnum(f["amount_at_stake"]),
                   "use_case": f["use_case"], "title": f["title"]}
        append_csv(cdir(cid, "review", "review_log.csv"), [{"at": st[fid]["at"], "by": by, "finding_id": fid, "use_case": f["use_case"], "decision": dec,
                                                             "reason": why, "amount": fnum(f["amount_at_stake"]), "rule": f["rule_id_triggered"], "title": f["title"]}])
        ok += 1
    write_json(cdir(cid, "review", "review_state.json"), st)
    left = len(split(cid, F)[1])
    print(f"{cid}: recorded {ok} decision(s); {len(bad)} rejected; {left} still awaiting review")
    for b in bad: print("  REJECTED", b)
    return ok, bad, left


def status(cid):
    F = read_csv(cdir(cid, "findings", "findings_latest.csv")); k, p, d = split(cid, F)
    print(f"{cid}: kept {len(k)}, dropped {len(d)}, awaiting review {len(p)}")
    return len(k), len(p), len(d)


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: print(__doc__); sys.exit(1)
    if a[0] == "pending": [pending(c) for c in ([a[1]] if len(a) > 1 else company_ids())]
    elif a[0] == "record": record(a[1], a[2], *(a[3:4] or []))
    elif a[0] == "status": [status(c) for c in ([a[1]] if len(a) > 1 else company_ids())]
    else: print(__doc__); sys.exit(1)
