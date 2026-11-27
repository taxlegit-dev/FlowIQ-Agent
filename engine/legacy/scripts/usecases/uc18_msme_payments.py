"""
UC18 - MSME 45-day payment compliance (P2P-13; moved out of UC5). Code is needed: every MSME bill has to be matched to its payments.

MSME status: the company's vendor master (evidence type vendor_master: MSME category / Udyam no / written agreement) or the
rules-sheet list (UC18 msme_suppliers). Without either the check is Missing - never assumed.
Limit per supplier: the agreed days if there is a written agreement (never above 45), else 15 days (MSMED Act s.15).
(a) paid late: bill paid after the limit (interest u/s 16 MSMED Act is payable; not estimated here);
(b) unpaid beyond the limit on the as-of date: deduction is disallowed if still unpaid at the year end
    (s.43B(h) of the 1961 Act and its corresponding provision in the Income-tax Act, 2025).
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC18"
WHY = "MSME dues past the legal limit"


def _msme(D, ctx):
    V = X.register(ctx.cid, "vendor_master")
    out = {}
    if V is not None:
        c_v, c_m = X.col(V, "vendor", "supplier", "party", "name"), X.col(V, "msme", "msme_category", "enterprise")
        c_a, c_d, c_u = X.col(V, "written_agreement", "agreement"), X.col(V, "credit_days", "agreed"), X.col(V, "udyam")
        for _, r in V.iterrows():
            cat = str(r.get(c_m, "")).strip() if c_m else ""
            if not re.match(r"(?i)(micro|small)", cat): continue
            agree = str(r.get(c_a, "")).strip().lower() in ("yes", "y", "true", "1") if c_a else False
            days = X.num(r.get(c_d, 0)) if c_d else 0
            out[str(r[c_v]).strip()] = {"cat": cat, "limit": int(min(days, 45)) if (agree and days) else (45 if agree else 15),
                                        "basis": f"written agreement {int(days)} days (max 45)" if agree else "no written agreement - 15 days",
                                        "udyam": str(r.get(c_u, "")) if c_u else ""}
    listed = ctx.thresholds(ID).get("msme_suppliers") or (ctx.R["use_cases"].get("UC5", {}).get("thresholds", {}) or {}).get("msme_suppliers")
    for n in (listed if isinstance(listed, list) else [x.strip() for x in str(listed or "").split("|") if x.strip()]):
        out.setdefault(n, {"cat": "MSME (rules sheet)", "limit": 45, "basis": "rules sheet - assumed written agreement", "udyam": ""})
    return out


def detect(D, F, ctx):
    from common import inr
    MS = _msme(D, ctx)
    if not MS: return "Missing: MSME status of suppliers (vendor master with MSME category, or UC18 msme_suppliers on the rules sheet) - the 45-day rule is not checked"
    B = X.bills(D); asof = D["asof"]
    nb = B[(B["bill_type"] == "New Ref") & B["BASETYPE"].isin(["Purchase", "Journal"]) & B["ledger"].isin(MS)][["ledger", "bill_name", "d", "a", "voucher_key"]]
    pay = B[(B["bill_type"] == "Agst Ref") & (B["BASETYPE"] == "Payment") & B["ledger"].isin(MS)]
    sett = B[(B["bill_type"] == "Agst Ref") & (B["BASETYPE"] != "Payment") & B["ledger"].isin(MS)]   # debit notes / journals reduce the bill
    rows_late, rows_open = {}, {}
    for r in nb.itertuples():
        lim = MS[r.ledger]["limit"]; due = r.d + pd.Timedelta(days=lim); amt = abs(r.a)
        p = pay[(pay["ledger"] == r.ledger) & (pay["bill_name"] == r.bill_name) & (pay["d"] >= r.d)].sort_values("d")
        paid = p["a"].abs().sum()
        adj = sett[(sett["ledger"] == r.ledger) & (sett["bill_name"] == r.bill_name)]["a"].abs().sum()
        if paid > 0:
            last = p["d"].max()
            if last > due:
                rows_late.setdefault(r.ledger, []).append([r.bill_name, str(r.d.date()), str(due.date()), str(last.date()), round(min(paid, amt), 2), (last - r.d).days])
        if amt - paid - adj > 1 and asof > due:
            rows_open.setdefault(r.ledger, []).append([r.bill_name, str(r.d.date()), str(due.date()), "unpaid", round(amt - paid - adj, 2), (asof - r.d).days])
    for kind, groups in (("late", rows_late), ("open", rows_open)):
        for vend, rows in groups.items():
            m = MS[vend]; amt = sum(x[4] for x in rows)
            if kind == "late":
                title = f"{vend} ({m['cat']}): {len(rows)} bill(s) paid after the {m['limit']}-day MSME limit (up to {max(x[5] for x in rows)} days)"
                root = "MSME supplier paid after the legal limit - interest u/s 16 MSMED Act is payable"
                act_ = "Pay MSME bills within the limit; provide for the interest; tax team to note for the year-end"
            else:
                title = f"{vend} ({m['cat']}): ₹{inr(amt)} unpaid beyond the {m['limit']}-day MSME limit (oldest {max(x[5] for x in rows)} days)"
                root = "Dues to a micro / small enterprise past the legal limit - disallowed if unpaid at year end (" + X.act_ref("43B(h)", asof) + ")"
                act_ = "Include in the next payment run; tax team to review the year-end exposure"
            F.add(ID, title, amt, 0.0, f"UC18.msme_{kind}", root,
                  f"{len(rows)} bill(s); limit {m['limit']} days ({m['basis']}); Udyam {m['udyam'] or 'not stated'}; MSME status from the vendor master",
                  "Real-Tally + vendor master", act_, f"UC18|{kind}|{vend}", party=vend, risk="control_violation",
                  extra=f"subtype=msme;kind={kind};impact_basis=not estimated;rows=" + X.enc_rows(rows))
    F.status[f"{ID}_kpi"] = {"msme_suppliers": len(MS), "bills_checked": int(len(nb))}
    return ""


def prepare(f, x):
    sub = x["sub"]; rows = X.dec_rows(sub(f, "rows")); co = x["co"]; p = f.party
    cols = ["Bill", "Bill date", "Limit date", "Paid on", "Amount ₹", "Days"]
    A = X.action(x, "msme_dues", "MSME payment-limit alert", X.who(x, "accounts_payable", "finance_head"), [], cols, rows,
                 f"MSME supplier {p}: dues past the legal limit",
                 f"Hi,\n\n{p} is a micro / small enterprise. {f.title}:\n{{TABLE}}\n\nPlease pay within the limit and provide for interest under the MSMED Act; "
                 f"dues unpaid at the year end are not deductible.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Scheduled for payment", "Disputed bill"], "Alert sent to AP and the finance head", 3,
                 "Needs a person to finish (payment is made by the company)", "The bills are paid (Tally payment entries) or the dispute is recorded")
    return A, X.checks(f), "MSME dues past the legal limit"
