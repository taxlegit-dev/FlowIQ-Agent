"""
UC42 - Audit and tax-audit preparation (R2R-22). Code is needed: the other use cases' results are collected into one year-to-date
pack. Runs after the other use cases (RUN_LAST).

Areas (tax-audit reporting points under the Income-tax Act and the statutory audit): cash payments above the limit (UC4), MSME
dues (UC18), TDS defaults (UC17), GST differences (UC6 / UC38), depreciation and asset register (UC34), capital items in expenses
(UC25), suspense (UC36), stock valuation and count (UC30 / UC31), related-party / vendor links (UC22), PF / ESI (UC39), penalties
(UC5). For each: number of open points, amount, and what data is still missing. Written to findings/uc42/audit_pack.csv.
"""
import pandas as pd
from usecases import _lib as X
from common import cdir, write_csv

ID = "UC42"
WHY = "audit points to clear"
RUN_LAST = True
AREAS = [("Cash payments above the limit", ["UC4"], "40A(3)"), ("MSME dues beyond the limit", ["UC18"], "43B(h)"), ("TDS defaults", ["UC17"], "40(a)(ia)"),
         ("GST input credit / returns", ["UC6", "UC38"], ""), ("Depreciation and asset register", ["UC34"], "32"), ("Capital items in revenue", ["UC25"], "37"),
         ("Suspense balances", ["UC36"], ""), ("Stock valuation and count", ["UC30", "UC31", "UC29"], ""), ("Related parties / vendor links", ["UC22"], "40A(2)(b)"),
         ("PF / ESI deposits", ["UC39"], "36(1)(va)"), ("Interest and penalties", ["UC5"], "37"), ("Bank reconciliation", ["UC27"], ""), ("Cut-off (accruals / prepaids)", ["UC33"], "")]


def detect(D, F, ctx):
    from common import inr
    rows = []
    status = {}
    for area, ucs, sec in AREAS:
        fs = [r for r in F.rows if r["use_case"] in ucs and r["use_case"] != ID]
        amt = sum(float(r["amount_at_stake"]) for r in fs)
        ref = X.act_ref(sec, D["asof"]) if sec else "-"
        rows.append([area, ", ".join(ucs), len(fs), inr(amt), ref])
        status[area] = len(fs)
    write_csv(pd.DataFrame(rows, columns=["area", "use_cases", "open_points", "amount", "reference"]), cdir(ctx.cid, "findings", "uc42", "audit_pack.csv"))
    n = sum(r[2] for r in rows)
    if not n: return "0 findings: no open audit points"
    F.add(ID, f"Audit pack {D['asof'].date()}: {n} open point(s) across {sum(1 for r in rows if r[2])} area(s)", 0.0, 0.0, "UC42.audit_pack",
          "Year-to-date audit / tax-audit points from the other use cases", "; ".join(f"{r[0]}: {r[2]}" for r in rows if r[2]), "FlowIQ findings",
          "Clear the points through their own actions; share the pack with the auditor", f"UC42|{D['asof'].date()}", party="Audit", risk="control_violation",
          severity="low", floor=0, extra="subtype=pack;rows=" + X.enc_rows(rows))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "audit_pack", "Audit pack (internal)", X.who(x, "finance_head"), X.who(x, "tax_manager"), ["Area", "Use cases", "Open points", "Amount ₹", "Reference"], rows,
                 f"Audit / tax-audit pack - {co}", f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nEach point has its own action in the Action Hub; the pack is the year-end summary for the auditor.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Shared with the auditor", "Points being cleared"], "Pack sent to the finance head", 30,
                 "Needs a person to finish", "The open points are cleared")
    return A, X.checks(f), "Audit points open"
