"""
UC20 - Supplier advances and excess payments (P2P-15; absorbs catalogue P2P-08). Code is needed: bill-wise balances of every supplier.

From Tally bill-wise data (bills payable snapshot + bill allocations):
  (a) advance not adjusted: an Advance / On Account debit on a supplier older than advance_adjust_days with no bill against it;
  (b) paid above the bill: a supplier bill with a debit (negative) outstanding - more paid than billed;
  (c) supplier ledger in debit (closing) not explained by (a) / (b).
"""
import pandas as pd
from usecases import _lib as X

ID = "UC20"
WHY = "money with a supplier without a bill"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); age_lim = int(U.get("advance_adjust_days", 60))
    bp = D["bills_payable"].copy()
    if bp.empty: return "Missing: bill-wise supplier balances not in the stored data"
    bp["o"] = bp["outstanding"].map(X.num); bp["bd"] = pd.to_datetime(bp["bill_date"], errors="coerce")
    B = X.bills(D); asof = D["asof"]
    adv_refs = set(B.loc[B["bill_type"].isin(["Advance", "On Account"]) & (B["BASETYPE"] == "Payment"), "bill_name"].fillna("").astype(str))
    explained = {}
    for r in bp[bp["o"] < -1].itertuples():
        age = (asof - r.bd).days if pd.notna(r.bd) else 0
        isadv = str(r.bill_ref) in adv_refs or str(r.bill_ref).lower() in ("on account", "")
        if isadv and age <= age_lim: continue
        amt = -r.o
        vv = B[(B["ledger"] == r.party) & (B["bill_name"].astype(str) == str(r.bill_ref))]
        keys = "|".join(vv["voucher_key"].astype(str).unique()[:6])
        if isadv:
            F.add(ID, f"{r.party}: advance {r.bill_ref} ₹{inr(amt)} not adjusted for {age} days", amt, 0.0, "UC20.advance_unadjusted",
                  "Advance paid; no bill or delivery recorded against it", f"Advance dated {r.bd.date()}, {age} days old (limit {age_lim} days); no bill adjusted",
                  "Real-Tally", "Follow up for delivery / bill or refund; get the supplier's written confirmation", f"UC20|adv|{r.party}|{r.bill_ref}",
                  party=r.party, risk="working_capital", extra=f"subtype=advance;keys={keys};rows=" + X.enc_rows([[r.bill_ref, str(r.bd.date()), inr(amt), age]]))
        else:
            F.add(ID, f"{r.party}: paid ₹{inr(amt)} more than bill {r.bill_ref}", amt, amt, "UC20.paid_above_bill",
                  "More paid against the bill than billed", f"Bill {r.bill_ref} dated {r.bd.date()} shows a debit of ₹{inr(amt)} after payments",
                  "Real-Tally", "Adjust against the next bill or ask for a refund", f"UC20|over|{r.party}|{r.bill_ref}",
                  party=r.party, risk="leakage", extra=f"subtype=excess;keys={keys};rows=" + X.enc_rows([[r.bill_ref, str(r.bd.date()), inr(amt), age]]))
        explained[r.party] = explained.get(r.party, 0.0) + amt
    tb = D["trial_balance"]
    if not tb.empty:
        cr = X.ledgers_in(D, "Sundry Creditors")
        for r in tb[tb["ledger"].isin(cr)].itertuples():
            bal = X.num(r.closing)
            if bal >= -1: continue        # closing in Tally sign: negative = debit
            un = -bal - explained.get(r.ledger, 0.0)
            if un <= 1: continue
            F.add(ID, f"{r.ledger}: supplier ledger in debit ₹{inr(-bal)} ({'₹' + inr(un) + ' not explained by an advance / excess bill' if explained.get(r.ledger) else 'no open advance'})",
                  un, 0.0, "UC20.debit_balance", "Supplier owes us money (debit balance)", f"Closing debit ₹{inr(-bal)} on {asof.date()}",
                  "Real-Tally", "Get a balance confirmation; recover or adjust", f"UC20|debit|{r.ledger}", party=r.ledger, risk="working_capital",
                  extra=f"subtype=debit;rows=" + X.enc_rows([["Closing balance", str(asof.date()), inr(-bal), ""]]))
    return ""


def prepare(f, x):
    sub = x["sub"]; rows = X.dec_rows(sub(f, "rows")); co = x["co"]; p = f.party
    rc = x["party_rcpt"](x["C"], p)
    A = X.action(x, "advance_followup", "Advance / excess recovery request", [rc], X.who(x, "accounts_payable"), ["Reference", "Date", "Amount ₹", "Age (days)"], rows,
                 f"{co}: balance with you - {f.title.split(': ', 1)[-1]}",
                 f"Dear {p},\n\nOur books show the following amount with you:\n{{TABLE}}\n\nPlease confirm the balance and either send the bill / goods against it or refund it.\n"
                 f"Reply: {{RESPOND}}\n\nAccounts, {co}", ["Bill / goods to follow", "Refund will be sent", "Balance not agreed"],
                 "Request sent to the supplier", 10, "Needs a person to finish (supplier responds)", "A bill is adjusted against it or a refund is received (Tally)")
    return A, X.checks(f), "Supplier holds our money without a bill"
