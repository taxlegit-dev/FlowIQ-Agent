"""
UC40 - Budget vs actual (R2R-19). Code is needed: every budgeted ledger is compared with its movement month by month.

Budget from the company's budget file (evidence type budget: month, ledger, budget); Tally budgets are used when stored.
Actual = net debit movement of the ledger in the month. One finding per ledger whose actual exceeds the budget by more than
budget_tolerance_pct in any of the recent_months; the variance commentary is asked from the owner (drivers are not assumed).
"""
import pandas as pd
from usecases import _lib as X

ID = "UC40"
WHY = "cost above budget"


def detect(D, F, ctx):
    from common import inr
    B = X.register(ctx.cid, "budget")
    if B is None: return X.missing_reg(ctx, ID, "budget (month, ledger, budget)", "budget")
    U = ctx.thresholds(ID); tol = float(U.get("budget_tolerance_pct", 10)) / 100; rec = int(U.get("recent_months", 3))
    cm, cl, cb = X.col(B, "month"), X.col(B, "ledger"), X.col(B, "budget")
    L = X.lines(D); L["m"] = L["d"].dt.strftime("%Y-%m")
    act = (-L.groupby(["ledger", "m"])["a"].sum())
    months = sorted(set(B[cm]))
    recent = [m for m in months if m <= D["asof"].strftime("%Y-%m")][-rec:]
    for led, g in B.groupby(cl):
        rows, over = [], 0.0
        for _, r in g.sort_values(cm).iterrows():
            m = r[cm]; bud = X.num(r[cb]); a = float(act.get((led, m), 0.0))
            if m > D["asof"].strftime("%Y-%m"): continue
            v = a - bud
            rows.append([m, inr(bud), inr(a), inr(v), f"{100 * v / bud:+.0f}%" if bud else "-"])
            if m in recent and bud > 0 and v > bud * tol: over += v
        if over <= 0: continue
        F.add(ID, f"{led}: ₹{inr(over)} above budget in the last {len(recent)} month(s)", over, 0.0, "UC40.over_budget", "Cost above budget",
              "; ".join(f"{x[0]} actual ₹{x[2]} vs budget ₹{x[1]} ({x[4]})" for x in rows[-rec:]), "Real-Tally + budget",
              "Variance commentary from the ledger owner; corrective action", f"UC40|{led}", party=led, risk="leakage",
              extra="subtype=budget;rows=" + X.enc_rows(rows))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "variance_commentary", "Variance commentary request", X.who(x, "finance_head"), X.who(x, "production_head"), ["Month", "Budget ₹", "Actual ₹", "Variance ₹", "%"], rows,
                 f"Budget variance: {f.party}", f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease give the reason (price, volume, one-off, wrong posting) and the corrective action for the MIS.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Commentary given", "Wrong posting - to be corrected"], "Request sent", 7, "Needs a person to finish (owner explains)",
                 "The commentary is recorded")
    return A, X.checks(f), "Cost above budget"
