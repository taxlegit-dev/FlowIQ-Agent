"""
UC29 - WIP valuation (R2R-05). Code is needed: the shop-floor register is matched batch by batch with the WIP godown in Tally.

Book WIP = material held in WIP godowns (name matching wip_godown_regex), from the stock journals; batch numbers are read from the
narrations. Shop-floor register (evidence type wip_register): batch, item, quantity, % complete, material issued.
  (a) register batch with no material issue in Tally (WIP missing from the books);
  (b) book WIP valued at material only: conversion cost (BOM file: conversion per unit) x quantity x % complete is not included;
  (c) WIP in the books with no batch in the register.
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC29"
WHY = "WIP not valued correctly"


def detect(D, F, ctx):
    from common import inr
    W = X.register(ctx.cid, "wip_register")
    if W is None: return X.missing_reg(ctx, ID, "WIP / shop-floor register (batch, item, quantity, % complete)", "wip_register")
    U = ctx.thresholds(ID); rx = U.get("wip_godown_regex") or r"wip|shop floor|work in progress"
    M = X.stock_moves(D); wipg = {g for g in M["godown"].unique() if re.search(rx, str(g), re.I)}
    wm = M[M["godown"].isin(wipg)]
    book = {}
    for vk, g in wm.groupby("voucher_key"):
        n = str(g["NARRATION"].iloc[0]); b = (re.search(r"\b(?:batch\s*)?([A-Z]{2,4}-\d{3,5})\b", n) or [None, ""])[1]
        val = (g["amount"].abs() * g["q"].map(lambda q: 1 if q > 0 else -1)).sum()
        book[b or vk] = book.get(b or vk, 0.0) + val
    Bm = X.register(ctx.cid, "bom"); conv = {}
    if Bm is not None:
        cf, cc = X.col(Bm, "finished_good", "finished", "product"), X.col(Bm, "conversion")
        if cf and cc: conv = {str(r[cf]).strip(): X.num(r[cc]) for _, r in Bm.iterrows()}
    cb, ci, cq, cp, cm = X.col(W, "batch"), X.col(W, "item"), X.col(W, "qty"), X.col(W, "complete"), X.col(W, "material")
    reg_b = set()
    for _, r in W.iterrows():
        b = str(r[cb]).strip(); reg_b.add(b); it = str(r[ci]).strip(); q = X.num(r[cq]); pct = X.num(r[cp]) / 100 if cp else 0; mat = X.num(r[cm]) if cm else 0
        cv = conv.get(it, 0) * q * pct
        if b not in book:
            F.add(ID, f"WIP batch {b} ({q:,.0f} {it}, {pct * 100:.0f}% complete) is in the shop-floor register but no material issue is in Tally", mat + cv, 0.0, "UC29.missing_in_books",
                  "Work in progress missing from the books (material issued not entered)", f"Register: material ₹{inr(mat)}, conversion for {pct * 100:.0f}% ₹{inr(cv)}; no stock journal to the WIP godown names this batch",
                  "WIP register", "Stores to post the material issue; value WIP at month end", f"UC29|missing|{b}", item=it, risk="control_violation",
                  extra=f"subtype=missing;rows=" + X.enc_rows([[b, it, f"{q:,.0f}", f"{pct * 100:.0f}%", inr(mat), "not in books", inr(mat + cv)]]))
        elif cv > 0:
            F.add(ID, f"WIP batch {b}: book value ₹{inr(book[b])} is material only - conversion ₹{inr(cv)} for {pct * 100:.0f}% completion not included", cv, 0.0, "UC29.conversion_missing",
                  "WIP valued at material cost only", f"Conversion per unit ₹{conv.get(it, 0):,.2f} (BOM file) x {q:,.0f} x {pct * 100:.0f}%", "Real-Tally + WIP register + BOM",
                  "Month-end WIP valuation entry (memo) for approval", f"UC29|conv|{b}", item=it, risk="control_violation", floor=0,
                  extra=f"subtype=conversion;rows=" + X.enc_rows([[b, it, f"{q:,.0f}", f"{pct * 100:.0f}%", inr(book[b]), inr(cv), inr(book[b] + cv)]]))
    for b, v in book.items():
        if b not in reg_b and abs(v) > 1:
            F.add(ID, f"WIP in the books for {b} (₹{inr(v)}) has no batch in the shop-floor register", abs(v), 0.0, "UC29.missing_in_register",
                  "Book WIP not supported by the shop floor", "WIP godown balance with no register batch", "Real-Tally + WIP register", "Confirm with production; transfer back or complete the batch",
                  f"UC29|book|{b}", risk="control_violation", extra="subtype=book;rows=" + X.enc_rows([[b, "", "", "", inr(v), "", ""]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "wip_valuation", "WIP valuation task", X.who(x, "accountant", "production_head"), X.who(x, "finance_head"),
                 ["Batch", "Item", "Qty", "% complete", "Material ₹", "Conversion ₹ / books", "WIP value ₹"], rows, f"WIP valuation: {f.title.split(':')[0]}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease post the missing material issue / the month-end WIP valuation entry after checking with the shop floor.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Posted in Tally", "Register corrected"], "Task sent", 5, "Needs a person to finish (entry in Tally)",
                 "The WIP godown in Tally agrees with the register")
    return A, X.checks(f), "WIP not valued correctly"
