"""positions.py - one calculation of what customers owe and what is overdue, used by the Overview, the daily history, the
Impact report and the Action report (the same method UC1 uses, so every screen shows the same figures).

Receivables: each customer's open bills from Tally (bill-wise), measured at the reporting date (common.reporting_date).
Receipts posted On Account (not against a bill) are applied to the oldest bills first, as Tally would on allocation, so a
customer whose ledger is settled never shows as overdue. Bills are capped at the ledger balance.
Payables: the same for suppliers. Monthly pulse: billed to customers / collected from customers and billed by suppliers /
paid to suppliers, from the customer and supplier ledger lines (loans, capital and transfers are not counted).
Usage: python3 scripts/positions.py <company_id>
"""
import glob, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import pandas as pd
from common import cdir, read_csv, fnum, rules, overdue_as_of, reporting_date


def _latest(cid, name):
    snaps = sorted(glob.glob(os.path.join(cdir(cid, "data", "balances"), "*")))
    return read_csv(os.path.join(snaps[-1], name)) if snaps else pd.DataFrame()


def _trim(bills, balance):
    """Open bills after unallocated credit is applied to the oldest first; capped at the ledger balance."""
    total = sum(o for _, _, o, _ in bills)
    left = max(0.0, total - max(0.0, balance))
    out = []
    for ref, od, o, due in sorted(bills, key=lambda x: -x[1]):
        use = min(o, left); left -= use
        if o - use > 0.5: out.append((ref, od, round(o - use, 2), due))
    return out


def open_bills(cid, side="receivable"):
    """{party: [(bill_ref, overdue_days, open_amount, due_date)]} after On Account credit; plus the ledger balance per party."""
    b = overdue_as_of(_latest(cid, "bills_receivable.csv" if side == "receivable" else "bills_payable.csv"), cid)
    from detect_changes import remap_trial_balance
    tb = remap_trial_balance(_latest(cid, "trial_balance.csv"), cid)   # company group_mapping
    if tb.empty: return {}, {}
    grp, sign = ("Sundry Debtors", -1) if side == "receivable" else ("Sundry Creditors", 1)
    led = (sign * tb[tb["primary_group"] == grp].set_index("ledger")["closing"].map(fnum)).to_dict()   # +ve = owed
    out = {}
    if b is not None and not b.empty:
        b = b.assign(o=b["outstanding"].map(fnum), od=pd.to_numeric(b["overdue_days"], errors="coerce"))   # NaN = no due date in Tally
        for party, g in b[b["o"] > 0].groupby("party"):
            kept = _trim(list(zip(g["bill_ref"].astype(str), g["od"].fillna(-1), g["o"], g.get("due_date", pd.Series([""] * len(g))).astype(str))),
                         led.get(party, 0.0))
            if kept: out[party] = kept
    return out, led


def bills_frame(cid, side="receivable"):
    """The open bills as a table (party, bill_ref, overdue_days, outstanding, due_date) after On Account credit - what the MIS,
    the Overview and UC1 all age. overdue_days is NaN where Tally has no due date."""
    bills, _ = open_bills(cid, side)
    rows = [{"party": p, "bill_ref": r, "overdue_days": (od if od == od and od >= 0 else float("nan")), "outstanding": o, "due_date": due}
            for p, xs in bills.items() for r, od, o, due in xs]
    return pd.DataFrame(rows, columns=["party", "bill_ref", "overdue_days", "outstanding", "due_date"])


def ageing(cid, side="receivable"):
    """Buckets of open bills by days overdue (edges from the UC1 rules), the overdue total, the top overdue parties, and how
    the bill-wise total reconciles to the ledger balances."""
    edges = list((rules(cid).get("use_cases", {}).get("UC1", {}).get("thresholds", {}) or {}).get("ageing_buckets") or [30, 60, 90, 180])
    labels = ["Not due"] + [f"{a + 1}-{e}" for a, e in zip([0] + edges[:-1], edges)] + [f"{edges[-1]}+"]
    bills, led = open_bills(cid, side)
    amt = {l: 0.0 for l in labels}; no_terms = 0.0; per = {}; o60 = o90 = 0.0
    for party, rows in bills.items():
        for _, od, o, _ in rows:
            if od != od or od < 0:                       # no due date in Tally: shown as missing terms, never as overdue
                no_terms += o; continue
            lab = labels[0] if od <= 0 else next((labels[i + 1] for i, e in enumerate(edges) if od <= e), labels[-1])
            amt[lab] += o
            if od > 0: per[party] = per.get(party, 0.0) + o
            if od > 60: o60 += o
            if od > 90: o90 += o
    ledger_total = sum(max(0.0, v) for v in led.values())
    billwise = sum(amt.values()) + no_terms
    top = sorted(per.items(), key=lambda x: -x[1])[:10]
    return {"buckets": [{"bucket": l, "amount": round(v, 2)} for l, v in amt.items()],
            "overdue": round(sum(v for l, v in amt.items() if l != "Not due"), 2), "over_60": round(o60, 2), "over_90": round(o90, 2),
            "no_terms": round(no_terms, 2),
            "billwise_open": round(billwise, 2), "ledger_total": round(ledger_total, 2),
            "not_billwise": round(max(0.0, ledger_total - billwise), 2),
            "top_overdue": [{"party": p, "overdue": round(a, 2), "ledger_balance": round(led.get(p, 0.0), 2),
                             "oldest_days": int(max(od for _, od, _, _ in bills[p] if od == od))} for p, a in top]}


def monthly(cid, months=12):
    """Per month: billed to / collected from customers, billed by / paid to suppliers (party ledger lines only)."""
    try:
        from run_usecases import load
        D = load(cid)
    except Exception:
        return []
    L = D.get("L_live")
    if L is None or L.empty or "pg" not in L: return []
    L = L.assign(m=pd.to_datetime(L["d"]).dt.to_period("M").astype(str))
    deb, cre = L[L["pg"] == "Sundry Debtors"], L[L["pg"] == "Sundry Creditors"]
    nb = lambda x: ~x["BASETYPE"].isin(["Receipt", "Payment", "Contra"])
    rows = {}
    def add(df, key, sign):
        for m, v in df.groupby("m")["a"].sum().items(): rows.setdefault(m, {})[key] = round(sign * float(v), 2)
    add(deb[(deb["a"] < 0) & nb(deb)], "billed", -1)                       # debits to customers other than receipts
    add(deb[(deb["a"] > 0) & (deb["BASETYPE"] == "Receipt")], "collected", 1)
    add(cre[(cre["a"] > 0) & nb(cre)], "bought", 1)                         # credits to suppliers other than payments
    add(cre[(cre["a"] < 0) & (cre["BASETYPE"] == "Payment")], "paid", -1)
    out = [{"period": m, "billed": r.get("billed", 0.0), "collected": r.get("collected", 0.0), "bought": r.get("bought", 0.0), "paid": r.get("paid", 0.0)}
           for m, r in sorted(rows.items())]
    return out[-months:]


def overview(cid):
    """Everything the Overview shows, in one file (outcomes/overview.json)."""
    from build_dashboard import fin_position
    try:
        pos = fin_position(cid) or {}
    except Exception:
        pos = {}
    rec, pay = ageing(cid, "receivable"), ageing(cid, "payable")
    try:                                               # profit and loss, funding and expenses from the Tally group tree (gen_financials.py)
        import gen_financials
        fin = gen_financials.company(cdir(cid, "data"))
    except Exception as e:                             # optional: the Overview shows "not available" for these figures
        fin = {"error": str(e)[:300]}
    return {"reporting_date": reporting_date(cid).date().isoformat(), "position": pos, "receivables": rec,
            "payables": {k: pay[k] for k in ("overdue", "over_60", "over_90", "billwise_open", "ledger_total", "buckets")}, "monthly": monthly(cid),
            "financials": fin, "outcome_metric": _outcome_metric(cid)}


def _outcome_metric(cid):
    """Which of the four outcome metrics each use case feeds (rules.yaml outcome_mapping), for the Business Impact screen."""
    try:
        from common import rules
        om = rules(cid).get("outcome_mapping") or {}
        return {"use_case_metric": dict(om.get("use_case_metric") or {}), "realised_definition": om.get("realised_definition", "")}
    except Exception:
        return {}


def write(cid):
    from common import write_json
    o = overview(cid)
    write_json(cdir(cid, "outcomes", "overview.json"), o)
    return o


if __name__ == "__main__":
    from common import company_ids
    for c in ([sys.argv[1]] if len(sys.argv) > 1 else company_ids()):
        o = write(c); print(c, "overdue", o["receivables"]["overdue"], "receivables", o["position"].get("receivables"))
