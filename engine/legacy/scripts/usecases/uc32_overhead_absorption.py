"""
UC32 - Overhead absorption (R2R-08). Code is needed: conversion absorbed in every production voucher is compared with the overhead
ledgers month by month.

Absorbed (per month) = value of finished goods produced less the material issued in the same production vouchers (the conversion
the costing adds). Actual = debits to factory overhead ledgers (rules-sheet pattern) in the month. Under-absorption above
under_absorption_pct of the absorbed amount in the recent months is reported; machine hours (register) are shown as the driver.
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC32"
WHY = "overheads under-absorbed"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); tol = float(U.get("under_absorption_pct", 10)) / 100; rec = int(U.get("recent_months", 3))
    rx = U.get("overhead_ledger_regex") or r"power|fuel|factory rent|wages|consumable|repairs.*plant|stores & spares|job work"
    SJ = X.items(D, "Stock Journal")
    if SJ.empty: return "0 findings: no production vouchers"
    Bm = X.register(ctx.cid, "bom"); fgs = set()
    if Bm is not None:
        cf = X.col(Bm, "finished_good", "finished", "product"); fgs = {str(x).strip() for x in Bm[cf]} if cf else set()
    fgs = fgs or set(D["stock_items"].loc[D["stock_items"]["PARENT"].astype(str).str.contains("finished", case=False), "NAME"])
    absorbed = {}
    for vk, g in SJ.groupby("voucher_key"):
        ins = g[(g["is_inward"].astype(str) == "Yes")]; outs = g[g["is_inward"].astype(str) != "Yes"]
        if not ins["item"].isin(fgs).any() or outs.empty: continue
        m = g["d"].iloc[0].strftime("%Y-%m")
        absorbed[m] = absorbed.get(m, 0.0) + ins["amount"].abs().sum() - outs["amount"].abs().sum()
    L = X.lines(D); oh = L[L["pg"].isin(["Direct Expenses", "Indirect Expenses"]) & L["ledger"].str.contains(rx, case=False, regex=True)]
    oh = oh[~oh["ledger"].str.contains("freight", case=False)]
    actual = (-oh["a"]).groupby(oh["d"].dt.strftime("%Y-%m")).sum()
    MH = X.register(ctx.cid, "machine_hours"); hrs = {}
    if MH is not None:
        cm, ch = X.col(MH, "month"), X.col(MH, "machine_hours", "hours")
        if cm and ch: hrs = MH.groupby(cm)[ch].apply(lambda s: s.map(X.num).sum()).to_dict()
    months = sorted(set(absorbed) | set(actual.index))
    table = [[m, inr(actual.get(m, 0.0)), inr(absorbed.get(m, 0.0)), inr(actual.get(m, 0.0) - absorbed.get(m, 0.0)),
              f"{100 * (actual.get(m, 0.0) / absorbed[m] - 1):+.0f}%" if absorbed.get(m) else "-", f"{hrs.get(m, 0):,.0f}" if hrs else "-"] for m in months]
    for m in months[-rec:]:
        a, b = actual.get(m, 0.0), absorbed.get(m, 0.0)
        if b <= 0 or a - b <= b * tol: continue
        F.add(ID, f"{m}: factory overheads ₹{inr(a)} vs ₹{inr(b)} absorbed in production - under-absorbed ₹{inr(a - b)} ({100 * (a / b - 1):.0f}%)", a - b, 0.0, "UC32.under_absorbed",
              "Product cost understated: overheads not recovered through the costing rate", f"Overhead ledgers matching the rules-sheet pattern; machine hours {hrs.get(m, 'not given')}",
              "Real-Tally" + (" + machine hours" if hrs else ""), "Costing review with the production head; revise the conversion rate if persistent",
              f"UC32|{m}", party="Costing", risk="leakage", extra="subtype=absorption;rows=" + X.enc_rows(table))
    if not hrs: F.status[f"{ID}_review"] = "Missing: machine-hours register (evidence type machine_hours) - the activity driver is not shown"
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "costing_review", "Costing review (internal)", X.who(x, "production_head"), X.who(x, "finance_head"),
                 ["Month", "Actual overheads ₹", "Absorbed ₹", "Under / (over) ₹", "Variance", "Machine hours"], rows, f"Overhead absorption: {f.title.split(':')[0]}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease explain the variance (volume, power cost, idle time) and say whether the conversion rate in the costing should change.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Explained - temporary", "Revise the costing rate"], "Sent to the production head", 14,
                 "Needs a person to finish (costing decision)", "The decision is recorded")
    return A, X.checks(f), "Overheads under-absorbed"
