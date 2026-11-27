"""
UC34 - Fixed asset register and depreciation (R2R-11). Code is needed: the register is compared with the fixed-asset ledgers and
depreciation is recomputed block by block.

Register (evidence type fixed_asset_register): asset, block, date put to use, cost, opening WDV, rate (WDV), status (in use / sold),
in books. Books = Tally ledgers under Fixed Assets; depreciation = debits to ledgers named 'Depreciation'.
  (a) depreciation to date: expected = opening WDV x rate x months elapsed / 12 (additions from the date put to use, assets sold up
      to the sale date) vs depreciation booked in the year - shortfall;
  (b) register asset in use but not in the books (or booked elsewhere);
  (c) register asset sold, still carried in the books (no credit to the block in the year).
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC34"
WHY = "asset register and books differ"


def detect(D, F, ctx):
    from common import inr
    R = X.register(ctx.cid, "fixed_asset_register")
    if R is None: return X.missing_reg(ctx, ID, "fixed asset register (asset, block, date put to use, cost, WDV, rate, status)", "fixed_asset_register")
    asof = D["asof"]; fy0 = pd.Timestamp(year=asof.year if asof.month >= 4 else asof.year - 1, month=4, day=1)
    ca, cb, cdt, cc, cw, cr, cs, cbk = (X.col(R, "asset"), X.col(R, "block"), X.col(R, "date_put", "date"), X.col(R, "cost"), X.col(R, "wdv"),
                                       X.col(R, "rate"), X.col(R, "status"), X.col(R, "in_books"))
    L = X.lines(D); fa = L[L["pg"] == "Fixed Assets"]
    dep_led = {n for n in D["lp"] if re.search(r"(?i)^depreciation$|depreciation a/?c", n) and D["lp"][n] in ("Indirect Expenses", "Direct Expenses")}
    dep_booked = -L[L["ledger"].isin(dep_led) & (L["d"] >= fy0)]["a"].sum()
    exp_tot, rows = 0.0, []
    for _, r in R.iterrows():
        a, blk = str(r[ca]), str(r[cb]); rate = X.num(r[cr]) / 100; wdv = X.num(r[cw]); cost = X.num(r[cc]); st = str(r[cs]).lower() if cs else ""
        put = pd.to_datetime(r[cdt], errors="coerce") if cdt else pd.NaT
        inb = str(r[cbk]).lower() if cbk else "yes"
        start = max(fy0, put) if pd.notna(put) and put > fy0 else fy0
        end = asof
        m = re.search(r"sold\s*(\d{1,2}[-/ ][A-Za-z]{3}[-/ ]\d{4}|\d{4}-\d{2}-\d{2})", st, re.I)
        if m: end = min(asof, pd.to_datetime(m.group(1), dayfirst=True, errors="coerce"))
        base = wdv if (pd.isna(put) or put < fy0) else cost
        if inb.startswith("no"):
            F.add(ID, f"{a}: in use per the asset register (₹{inr(cost)}, put to use {put.date() if pd.notna(put) else '-'}) but not in the fixed-asset ledgers", cost, 0.0,
                  "UC34.not_in_books", "Asset in use not capitalised - profit / assets misstated", f"Register: {str(r[cbk])}", "Fixed asset register + Tally",
                  "Capitalise (reclassification journal) and depreciate from the date put to use", f"UC34|nib|{a}", risk="control_violation",
                  extra="subtype=notinbooks;rows=" + X.enc_rows([[a, blk, str(put.date()) if pd.notna(put) else "", inr(cost), "not in books"]]))
            continue
        if m:
            cr_blk = fa[(fa["ledger"] == blk) & (fa["a"] > 0) & (fa["d"] >= fy0)]["a"].sum()
            if cr_blk < cost - 1:
                F.add(ID, f"{a}: sold per the register ({m.group(1)}) but still in {blk} at cost ₹{inr(cost)}", cost, 0.0, "UC34.disposal_not_recorded",
                      "Asset disposal not recorded - asset and depreciation overstated, profit / loss on sale not booked", f"No credit to {blk} in the year for this asset",
                      "Fixed asset register + Tally", "Disposal journal for approval (remove cost and depreciation; book profit / loss)", f"UC34|disp|{a}", risk="control_violation",
                      extra="subtype=disposal;rows=" + X.enc_rows([[a, blk, m.group(1), inr(cost), "still in books"]]))
        months = max(0.0, (end - start).days / 30.4375)
        e = base * rate * months / 12; exp_tot += e
        rows.append([a, blk, inr(base), f"{rate * 100:.0f}%", f"{months:.1f}", inr(e)])
    if exp_tot - dep_booked > 1000:
        F.add(ID, f"Depreciation booked ₹{inr(dep_booked)} vs ₹{inr(exp_tot)} due to {asof.date()} per the asset register - short ₹{inr(exp_tot - dep_booked)}",
              exp_tot - dep_booked, 0.0, "UC34.depreciation_short", "Depreciation not booked for the period", f"Expected per register (WDV x rate x months / 12); booked to {', '.join(sorted(dep_led)) or 'no depreciation ledger'}",
              "Fixed asset register + Tally", "Depreciation journal for approval", f"UC34|dep|{asof.date()}", party="Fixed assets", risk="control_violation",
              extra="subtype=depreciation;rows=" + X.enc_rows(rows + [["Total due", "", "", "", "", inr(exp_tot)], ["Booked", "", "", "", "", inr(dep_booked)]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]; k = x["sub"](f, "subtype")
    cols = ["Asset", "Block", "Base ₹", "Rate", "Months", "Depreciation ₹"] if k == "depreciation" else ["Asset", "Block", "Date", "Cost ₹", "Status"]
    A = X.action(x, "fa_journal", "Fixed-asset journal proposal (for approval)", X.who(x, "accountant"), X.who(x, "finance_head"), cols, rows,
                 f"Fixed assets: {f.title.split(':')[0][:70]}", f"Hi,\n\n{f.title}.\n{{TABLE}}\n\n{f.recommended_action}.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Journal posted", "Register to be corrected"], "Proposal sent to the accountant", 7, "Needs a person to finish (accountant posts the journal)",
                 "The journal is found in Tally and the register agrees")
    return A, X.checks(f), "Fixed-asset register and books differ"
