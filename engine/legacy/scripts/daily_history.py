"""daily_history.py - the figures of one company at the end of a day (companies/<cid>/history/daily/<date>.json).

Written after every run (action_engine.run), so the latest run of a day is that day's figures: financial position from the
books as synced, receivables / payables ageing, open findings and money at stake (reviewed and kept), actions and their
states, follow-ups sent, replies, results confirmed in Tally - plus what happened that day. The Impact report, the Action
report and the actionable report read these files; nothing here is company-specific.
Usage: python3 scripts/daily_history.py [<company_id>] [<YYYY-MM-DD>]
"""
import glob, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from common import cdir, read_csv, read_json, write_json, fnum, TODAY, company_ids


def _age(b):
    if b is None or b.empty or "outstanding" not in b: return {}
    o = b["outstanding"].map(fnum); od = b["overdue_days"].map(fnum) if "overdue_days" in b else o * 0
    return {"total": round(o[o > 0].sum()), "overdue": round(o[(od > 0) & (o > 0)].sum()), "over_60": round(o[(od > 60) & (o > 0)].sum()),
            "over_90": round(o[(od > 90) & (o > 0)].sum())}


def write(cid, day=None):
    import finding_review
    from build_dashboard import fin_position
    day = str(day or TODAY.isoformat())[:10]
    try:
        pos = fin_position(cid) or {}
    except Exception:
        pos = {}
    import positions                                  # the same overdue figures as UC1 and the Overview
    def age(side):
        try:
            a = positions.ageing(cid, side)
            return {"total": round(a["billwise_open"]), "overdue": round(a["overdue"]), "over_60": round(a["over_60"]), "over_90": round(a["over_90"])}
        except Exception:
            return {}
    F = read_csv(cdir(cid, "findings", "findings_latest.csv"))
    Fk = finding_review.split(cid, F)[0] if not F.empty else F
    if Fk is not None and not Fk.empty and "counted_in_outcomes" in Fk:
        Fk = Fk[Fk["counted_in_outcomes"].astype(str) != "False"]
    acts = read_json(cdir(cid, "actions", "actions.json"), {"actions": []}).get("actions", [])
    prep = set((read_json(cdir(cid, "actions", "prepared_actions.json"), {}) or {}).get("prepared", {}))
    if Fk is not None and not Fk.empty:   # an alert folded into another area's action is counted there, not twice
        Fk = Fk[Fk["finding_id"].isin(prep) | Fk["finding_id"].isin({a["finding_id"] for a in acts})]
    cl = read_json(cdir(cid, "comms", "comm_log.json"), {"actions": {}}).get("actions", {})
    oc = read_json(cdir(cid, "outcomes", "outcomes.json"), {}) or {}
    A = {a["finding_id"]: a for a in acts}
    st = lambda a: a.get("status")
    by_uc = {}
    for f in (Fk.itertuples() if Fk is not None and not Fk.empty else []):
        u = by_uc.setdefault(f.use_case, {"open": 0, "at_stake": 0.0, "expected": 0.0})
        if st(A.get(f.finding_id, {})) != "Closed":
            u["open"] += 1; u["at_stake"] += fnum(f.amount_at_stake); u["expected"] += fnum(getattr(f, "expected_impact", 0))
    realised = sum(fnum(a.get("realised")) for a in acts if st(a) == "Closed") + sum(fnum(a.get("realised_so_far")) for a in acts if st(a) != "Closed")
    ev_today = []
    for fid, x in cl.items():
        for e in x.get("events", []):
            if str(e.get("at", ""))[:10] == day:
                ev_today.append({"finding_id": fid, "party": x.get("party"), "use_case": x.get("use_case"), "kind": e["kind"], "step": e.get("step"),
                                 "tone": e.get("tone"), "label": e.get("label"), "text": (e.get("subject") or e.get("text") or "")[:160],
                                 "amount": e.get("amount") or x.get("amount")})
    ch = read_csv(cdir(cid, "sync", "changes_log.csv"))
    tally_today = []
    if not ch.empty and {"detected_at", "table"} <= set(ch.columns):
        c = ch[(ch["detected_at"].astype(str).str[:10] == day) & (ch["table"].astype(str) == "vouchers")]
        for r in c.to_dict("records"):
            tally_today.append({k: r.get(k, "") for k in ("change", "voucher_type", "voucher_no", "party")} | {"date": r.get("txn_date", ""), "amount": fnum(r.get("amount"))})
    snap = {"date": day, "company": cid, "books_as_of": pos.get("as_on"),
            "position": {k: pos.get(k) for k in ("revenue", "receivables", "payables", "cash_bank", "inventory", "dso", "dpo", "dio", "ccc", "working_capital", "gst_input_balance")},
            "receivables": age("receivable"), "payables": age("payable"),
            "findings": {"open": sum(u["open"] for u in by_uc.values()), "at_stake": round(sum(u["at_stake"] for u in by_uc.values())),
                         "expected": round(sum(u["expected"] for u in by_uc.values())),
                         "by_use_case": {k: {kk: round(vv) if isinstance(vv, float) else vv for kk, vv in v.items()} for k, v in by_uc.items()}},
            "actions": {"approved": sum(1 for a in acts if a.get("executed_at")), "waiting": sum(1 for a in acts if st(a) == "Waiting for Tally confirmation"),
                        "closed": sum(1 for a in acts if st(a) == "Closed"), "realised": round(realised),
                        "identified": round(fnum((oc.get("total") or {}).get("identified")))},
            "followups": {"messages_sent": sum(x.get("messages_sent", 0) for x in cl.values()), "reminders_sent": sum(x.get("reminders_sent", 0) for x in cl.values()),
                          "replied": sum(1 for x in cl.values() if x.get("replied")), "escalated": sum(1 for x in cl.values() if x.get("escalated")),
                          "drafts_waiting": sum(1 for x in cl.values() if x.get("state") == "draft_ready"),
                          "awaiting_first_approval": sum(1 for x in cl.values() if x.get("state") == "awaiting_first_approval")},
            "today": {"events": ev_today, "tally": tally_today}}
    write_json(cdir(cid, "history", "daily", f"{day}.json"), snap)
    return snap


if __name__ == "__main__":
    day = sys.argv[2] if len(sys.argv) > 2 else None
    for c in ([sys.argv[1]] if len(sys.argv) > 1 else company_ids()):
        s = write(c, day); print(c, s["date"], "open", s["findings"]["open"], "realised", s["actions"]["realised"])
