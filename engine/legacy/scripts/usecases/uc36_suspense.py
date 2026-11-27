"""
UC36 - Suspense and clearing accounts (R2R-13). Code is needed: open items on suspense ledgers are netted entry by entry.

Ledgers under the Suspense A/c group, or matching suspense_ledger_regex. Debits and credits are netted first-in first-out by
amount and date; items left open longer than suspense_age_days are reported one by one, with the voucher, narration and the bank
/ party side - so the clearing entry can be proposed after review.
"""
import pandas as pd
from usecases import _lib as X

ID = "UC36"
WHY = "items parked in suspense"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); age = int(U.get("suspense_age_days", 15)); rx = U.get("suspense_ledger_regex") or r"suspense|clearing|unidentified|to be identified"
    led = {n for n, g in D["lp"].items() if g == "Suspense A/c"} | {n for n in D["lp"] if pd.Series([n]).str.contains(rx, case=False, regex=True).iloc[0]
                                                                    and D["lp"][n] not in ("Sundry Debtors", "Sundry Creditors")}
    if not led: return "Not applicable: no suspense / clearing ledger in Tally"
    L = X.lines(D); vv = D["vouchers"].set_index("voucher_key")
    asof = D["asof"]
    for n in sorted(led):
        g = L[L["ledger"] == n].sort_values("d")
        open_ = []
        for r in g.itertuples():
            amt = r.a; m = next((o for o in open_ if abs(o[1] + amt) < 0.5), None)    # exact reversal clears the item
            if m: open_.remove(m); continue
            open_.append([r, amt])
        for r, amt in open_:
            days = (asof - r.d).days
            if days <= age: continue
            other = L[(L["voucher_key"] == r.voucher_key) & (L["ledger"] != n)]["ledger"].tolist()
            nar = str(vv["NARRATION"].get(r.voucher_key, ""))
            F.add(ID, f"{n}: ₹{inr(abs(amt))} {'credit' if amt > 0 else 'debit'} from {r.d.date()} open for {days} days ({nar[:60]})", abs(amt), 0.0, "UC36.open_item",
                  "Unexplained entry parked in suspense", f"Voucher {vv['VOUCHERNUMBER'].get(r.voucher_key)} {r.BASETYPE}; other side: {', '.join(other) or '-'}; narration: {nar[:120]}",
                  "Real-Tally", "Identify the correct ledger / party; clearing journal for approval", f"UC36|{r.voucher_key}|{n}", risk="control_violation",
                  vouchers=str(vv["VOUCHERNUMBER"].get(r.voucher_key)), floor=0 if abs(amt) >= 1000 else None,
                  extra=f"subtype=suspense;keys={r.voucher_key};rows=" + X.enc_rows([[str(r.d.date()), vv["VOUCHERNUMBER"].get(r.voucher_key), ", ".join(other), inr(abs(amt)), days]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "suspense_clearing", "Suspense clearing (for approval)", X.who(x, "accountant"), X.who(x, "finance_head"), ["Date", "Voucher", "Other side", "Amount ₹", "Days open"], rows,
                 f"Suspense item to clear: {f.voucher_refs}", f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease identify the correct ledger / party (bank advice, customer statements, purchase dept) and post the clearing journal after approval.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Cleared in Tally", "Still being identified"], "Task sent to the accountant", 5,
                 "Needs a person to finish (accountant posts the journal)", "The suspense item is cleared in Tally")
    return A, X.checks(f), "Item parked in suspense"
