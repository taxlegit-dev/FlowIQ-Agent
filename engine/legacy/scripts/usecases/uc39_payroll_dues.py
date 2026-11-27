"""
UC39 - Payroll and statutory dues (R2R-18). Code is needed: the payroll register is tied to the salary bookings and the PF / ESI
ledgers are tied to the deposits month by month.

  (a) gross pay per the payroll register (evidence type payroll_register) vs salary / wage ledgers debited in the month;
  (b) PF / ESI: liability of month m (credits to PF / ESI payable ledgers) vs deposits made in month m+1 and their date vs the due date
      (15th of the next month). Late deposit = interest and damages; employer share is disallowed if paid after the return due date.
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC39"
WHY = "payroll / PF / ESI difference"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); tol = float(U.get("tolerance_rs", 100))
    L = X.lines(D); L["m"] = L["d"].dt.strftime("%Y-%m")
    sal = L[L["pg"].isin(["Direct Expenses", "Indirect Expenses"]) & L["ledger"].str.contains(r"(?i)salar|wage|bonus", regex=True) & (L["a"] < 0)]
    books = (-sal["a"]).groupby(sal["m"]).sum()
    P = X.register(ctx.cid, "payroll_register")
    if P is None:
        F.status[f"{ID}_review"] = "Missing: payroll register (evidence type payroll_register) - salary vs payroll not checked"
    else:
        cm, cg = X.col(P, "month"), X.col(P, "gross")
        reg = P.groupby(cm)[cg].apply(lambda s: s.map(X.num).sum())
        for m, g in reg.items():
            b = books.get(m, 0.0)
            if abs(b - g) <= tol: continue
            F.add(ID, f"{m}: salary booked ₹{inr(b)} vs payroll register ₹{inr(g)} - difference ₹{inr(g - b)}", abs(g - b), 0.0, "UC39.payroll_vs_books",
                  "Salary cost in the books differs from the payroll", f"Salary / wage ledgers in Tally vs the payroll register gross for {m}", "Real-Tally + payroll register",
                  "Pass the missing entry / correct the payroll after checking", f"UC39|pay|{m}", party="Payroll", risk="control_violation",
                  extra="subtype=payroll;rows=" + X.enc_rows([[m, "Gross pay", inr(g), inr(b), inr(g - b)]]))
    for kind, rx, due_day in (("PF", r"(?i)\b(pf|provident|epf)\b.*payable|payable.*\b(pf|epf)\b", int(U.get("pf_due_day", 15))), ("ESI", r"(?i)\besi(c)?\b.*payable", int(U.get("esi_due_day", 15)))):
        led = [n for n in D["lp"] if re.search(rx, n)]
        if not led: continue
        T = L[L["ledger"].isin(led)]
        liab = T[(T["a"] > 0) & (T["BASETYPE"] != "Payment")].groupby("m")["a"].sum()
        dep = T[(T["a"] < 0) & (T["BASETYPE"] == "Payment")]
        rows = []
        for m, v in liab.sort_index().items():
            y, mo = int(m[:4]), int(m[5:]); nm = f"{y + (mo == 12)}-{mo % 12 + 1:02d}"; due = pd.Timestamp(year=y + (mo == 12), month=mo % 12 + 1, day=due_day)
            if due > D["asof"]: continue
            dm = dep[dep["m"] == nm]; paid = -dm["a"].sum(); last = dm["d"].max() if len(dm) else None
            if paid + tol < v: rows.append([m, inr(v), inr(paid), str(due.date()), str(last.date()) if last is not None else "not paid", "short " + inr(v - paid)])
            elif last is not None and last > due: rows.append([m, inr(v), inr(paid), str(due.date()), str(last.date()), f"{(last - due).days} days late"])
        if rows:
            amt = sum(X.num(r[5].split(" ")[-1]) for r in rows if r[5].startswith("short"))
            F.add(ID, f"{kind} deposits: " + "; ".join(f"{r[0]} {r[5]}" for r in rows), amt, 0.0, f"UC39.{kind.lower()}_deposit",
                  f"{kind} deposited late / short - interest and damages; employer share disallowed if paid after the return due date",
                  f"Liability = credits to {', '.join(led)}; deposits = payments in the following month; due on the {due_day}th", "Real-Tally",
                  f"Deposit the balance / pay interest; set a {kind} due-date alert", f"UC39|{kind}", party="Statutory", risk="control_violation", severity="medium", floor=0,
                  extra="subtype=dues;rows=" + X.enc_rows(rows))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]; k = x["sub"](f, "subtype")
    cols = ["Month", "What", "Payroll ₹", "Books ₹", "Difference ₹"] if k == "payroll" else ["Month", "Liability ₹", "Deposited ₹", "Due", "Paid on", "Status"]
    A = X.action(x, "payroll_dues", "Payroll / statutory dues task", X.who(x, "finance_head", "accountant"), [], cols, rows, f"Payroll / dues: {f.title.split(':')[0][:60]}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\n{f.recommended_action}.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}", ["Corrected / deposited", "Explained"],
                 "Task sent", 5, "Needs a person to finish (entry / deposit)", "The entry or deposit is found in Tally")
    return A, X.checks(f), "Payroll / statutory dues not in order"
