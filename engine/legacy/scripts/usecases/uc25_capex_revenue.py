"""
UC25 - Capex vs revenue classification (P2P-22). Code is needed: every large expense / fixed-asset posting is screened.

  (a) capital item in an expense ledger: a debit of at least capex_min_rs to a Direct / Indirect Expenses ledger whose narration
      describes acquiring an asset (machine, equipment, installation, commissioning, new ...) and not a repair;
  (b) revenue item in a fixed-asset ledger: a debit to a Fixed Assets ledger whose narration describes maintenance, AMC, service,
      repair, insurance or rent.
The screen is text-based, so each finding goes through the mandatory review before any reclassification is proposed.
"""
import re
from usecases import _lib as X

ID = "UC25"
WHY = "capital vs revenue classification"
CAP = r"(?i)\b(machine|machinery|cnc|lathe|press|compressor|generator|equipment|installation|commissioning|plant|vehicle|car|laptop|computer|server|furniture|air ?condition|new line)\b"
REP = r"(?i)\b(repair|repairs|service|servicing|spare|spares|overhaul|maintenance|amc|replacement part)\b"
REV = r"(?i)\b(maintenance|amc|annual maintenance|service|servicing|repair|insurance|rent|consumable)\b"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); mn = float(U.get("capex_min_rs", 100000)); rmn = float(U.get("revenue_in_fa_min_rs", 10000))
    L = X.lines(D).copy()
    narr = D["vouchers"].set_index("voucher_key")["NARRATION"].fillna("").astype(str)
    vno = D["vouchers"].set_index("voucher_key")["VOUCHERNUMBER"]
    L["narr"] = L["voucher_key"].map(narr); L["text"] = L["narr"] + " " + L["ledger"]
    exp = L[L["pg"].isin(["Direct Expenses", "Indirect Expenses"]) & (L["a"] <= -mn)]
    for r in exp.itertuples():
        if not re.search(CAP, r.narr) or re.search(REP, r.narr): continue
        amt = -r.a
        F.add(ID, f"Possible capital asset charged to {r.ledger}: ₹{inr(amt)} on {r.d.date()} ({str(r.narr)[:70]})", amt, 0.0, "UC25.capital_in_expense",
              "An asset purchase appears to be booked as an expense - profit understated, asset missing from the register",
              f"Voucher {vno.get(r.voucher_key)}; narration: {r.narr[:160]}", "Real-Tally", "Reclassify to the fixed-asset ledger after review; add to the asset register",
              f"UC25|cap|{r.voucher_key}|{r.ledger}", party=r.PARTYLEDGERNAME, vouchers=str(vno.get(r.voucher_key)), risk="control_violation",
              extra=f"subtype=capital;keys={r.voucher_key};from={r.ledger};rows=" + X.enc_rows([[vno.get(r.voucher_key), str(r.d.date()), r.ledger, inr(amt), "Fixed asset ledger (to be chosen)"]]))
    fa = L[(L["pg"] == "Fixed Assets") & (L["a"] <= -rmn) & ~L["ledger"].str.contains("depreciation", case=False)]
    for r in fa.itertuples():
        if not re.search(REV, r.narr): continue
        amt = -r.a
        F.add(ID, f"Possible revenue expense debited to {r.ledger}: ₹{inr(amt)} on {r.d.date()} ({str(r.narr)[:70]})", amt, 0.0, "UC25.revenue_in_fa",
              "A running expense appears to be capitalised - asset overstated, expense understated",
              f"Voucher {vno.get(r.voucher_key)}; narration: {r.narr[:160]}", "Real-Tally", "Reclassify to the right expense ledger after review",
              f"UC25|rev|{r.voucher_key}|{r.ledger}", party=r.PARTYLEDGERNAME, vouchers=str(vno.get(r.voucher_key)), risk="control_violation",
              extra=f"subtype=revenue;keys={r.voucher_key};from={r.ledger};rows=" + X.enc_rows([[vno.get(r.voucher_key), str(r.d.date()), r.ledger, inr(amt), "Repairs / maintenance ledger (to be chosen)"]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "reclass_journal", "Reclassification journal (for approval)", X.who(x, "accountant"), X.who(x, "finance_head"), ["Voucher", "Date", "Booked to", "Amount ₹", "Move to"], rows,
                 f"Classification check: {f.title.split(':')[0]}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease check the bill. If confirmed, pass the reclassification journal (and update the fixed-asset register / depreciation).\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Reclassified in Tally", "Correct as booked"], "Task sent to the accountant", 7,
                 "Needs a person to finish (accountant posts the journal)", "A reclassification journal is found in Tally, or the decision is recorded")
    return A, X.checks(f), "Capital / revenue classification doubtful"
