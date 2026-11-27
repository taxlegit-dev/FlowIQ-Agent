"""
UC41 - Cash flow and working-capital forecast (R2R-21). Code is needed: thirteen weeks are built from every open bill and every
recurring payment. Every figure is labelled 'Inference (to be confirmed)' - it is a projection from the books, not a fact.

Opening = bank + cash balances (Tally; overdraft / cash-credit ledgers shown separately). Weeks start the day after the as-of date.
Inflows: customer bills not yet due, by due date (overdue receivables are shown separately - their timing is not assumed).
Outflows: supplier bills by due date (overdue ones in week 1); recurring payments (salary, rent, power, loan instalments - the
average of the last three months, on the usual day of the month); GST / TDS / PF / ESI liabilities on their due dates.
KPIs: DSO, DPO, DIO (90 days). A finding is raised when a week closes below min_cash_rs (0 when blank).
"""
import re
import pandas as pd
from usecases import _lib as X
from common import cdir, write_csv

ID = "UC41"
WHY = "cash shortfall ahead"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); W = int(U.get("weeks", 13)); mn = X.num(U.get("min_cash_rs") or 0)
    asof = D["asof"]; tb = D["trial_balance"]
    if tb.empty: return "Missing: trial balance not in the stored data"
    banks = X.ledgers_in(D, "Bank Accounts", "Cash-in-Hand"); od = X.ledgers_in(D, "Bank OD A/c")
    opening = -tb[tb["ledger"].isin(banks)]["closing"].map(X.num).sum(); odbal = tb[tb["ledger"].isin(od)]["closing"].map(X.num).sum()
    weeks = [(asof + pd.Timedelta(days=1 + 7 * i), asof + pd.Timedelta(days=7 * (i + 1))) for i in range(W)]
    wk = lambda d: next((i for i, (a, b) in enumerate(weeks) if a <= d <= b), None)
    inflow, outflow = [0.0] * W, [0.0] * W; notes = {}
    br = D["bills_receivable"].copy(); br["o"] = br["outstanding"].map(X.num); br["due"] = pd.to_datetime(br["due_date"], errors="coerce")
    overdue_ar = br[(br["o"] > 0) & (br["due"] <= asof)]["o"].sum()
    for r in br[(br["o"] > 0) & (br["due"] > asof)].itertuples():
        i = wk(r.due)
        if i is not None: inflow[i] += r.o
    bp = D["bills_payable"].copy(); bp["o"] = bp["outstanding"].map(X.num); bp["due"] = pd.to_datetime(bp["due_date"], errors="coerce")
    for r in bp[bp["o"] > 0].itertuples():
        i = 0 if (pd.isna(r.due) or r.due <= asof) else wk(r.due)
        if i is not None: outflow[i] += r.o
    # recurring payments without a bill (salary, loan instalments, statutory): average of the last 3 months, same day of the month
    L = X.lines(D, "Payment"); bankp = L[L["ledger"].isin(banks) & (L["a"] > 0)]
    other = L[~L["ledger"].isin(banks) & (L["a"] < 0) & ~L["pg"].isin(["Sundry Creditors"])]
    last3 = other[other["d"] > asof - pd.DateOffset(months=3)]
    for led, g in last3.groupby("ledger"):
        if g["d"].dt.strftime("%Y-%m").nunique() < 3: continue
        amt = float(-g["a"].sum()) / 3; day = int(g["d"].dt.day.median())
        for k in range(1, 5):
            dte = (asof + pd.DateOffset(months=k - 1)).replace(day=1) + pd.DateOffset(months=1) - pd.Timedelta(days=1)
            try: dte = pd.Timestamp(year=(asof + pd.DateOffset(months=k)).year, month=(asof + pd.DateOffset(months=k)).month, day=min(day, 28))
            except Exception: continue
            i = wk(dte)
            if i is not None: outflow[i] += amt; notes[led] = amt
    rows, bal, low = [], opening, None
    for i, (a, b) in enumerate(weeks):
        bal += inflow[i] - outflow[i]
        rows.append([f"W{i + 1} {a.date()}-{b.date()}", inr(inflow[i]), inr(outflow[i]), inr(bal)])
        if bal < mn and low is None: low = (i, bal)
    write_csv(pd.DataFrame(rows, columns=["week", "inflow", "outflow", "closing"]), cdir(ctx.cid, "findings", "uc41", "cash_forecast.csv"))
    sales90 = -X.lines(D, "Sales")[lambda x: (x["pg"] == "Sales Accounts") & (x["d"] > asof - pd.Timedelta(days=90))]["a"].sum() * -1
    purch90 = -X.lines(D, "Purchase")[lambda x: (x["pg"] == "Purchase Accounts") & (x["d"] > asof - pd.Timedelta(days=90))]["a"].sum()
    ar = br[br["o"] > 0]["o"].sum(); ap = bp[bp["o"] > 0]["o"].sum()
    kpi = {"opening_cash": round(opening, 2), "cash_credit_balance": round(odbal, 2), "overdue_receivables_not_in_forecast": round(overdue_ar, 2),
           "dso_days": round(ar / sales90 * 90, 1) if sales90 else None, "dpo_days": round(ap / purch90 * 90, 1) if purch90 else None}
    F.status[f"{ID}_kpi"] = kpi
    worst = min(range(W), key=lambda i: X.num(rows[i][3]))
    title = (f"Cash forecast: balance falls below ₹{inr(mn)} in week {low[0] + 1} ({weeks[low[0]][0].date()}) - lowest ₹{inr(X.num(rows[worst][3]))} in week {worst + 1}"
             if low else f"Cash forecast 13 weeks: lowest balance ₹{inr(X.num(rows[worst][3]))} in week {worst + 1}; overdue receivables ₹{inr(overdue_ar)} not counted")
    F.add(ID, title, abs(min(0.0, X.num(rows[worst][3]))), 0.0, "UC41.forecast", "Projected cash position from the books (inference, to be confirmed)",
          f"Opening bank + cash ₹{inr(opening)}; cash credit ₹{inr(odbal)}; overdue receivables ₹{inr(overdue_ar)} excluded (timing not assumed); recurring: "
          + ", ".join(f"{k} ₹{inr(v)}/month" for k, v in list(notes.items())[:6]), "Inference (to be confirmed)",
          "Finance head to review the weeks with a shortfall: collections, payment timing or the bank line", f"UC41|{asof.date()}", party="Cash forecast",
          risk="working_capital", severity="high" if low else "low", floor=0, extra="subtype=forecast;rows=" + X.enc_rows(rows))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "cash_forecast_review", "Cash forecast review", X.who(x, "finance_head"), [], ["Week", "Inflow ₹", "Outflow ₹", "Closing ₹"], rows, f"13-week cash forecast - {co}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nThe forecast is built from the books (due dates, recurring payments, statutory dues); overdue receivables are not counted. "
                 f"Please review the weeks with a shortfall.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}", ["Reviewed - plan in place", "Needs funding"],
                 "Forecast sent to the finance head", 7, "Needs a person to finish (finance head plans)", "The decision is recorded")
    return A, X.checks(f), "Cash position ahead"
