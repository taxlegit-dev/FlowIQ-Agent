"""
UC19 - Vendor payment run proposal (P2P-14). Code is needed: every open bill is ranked and checked against the other use cases.

Runs after the other use cases (RUN_LAST) because it uses their findings as holds.
Bills payable (Tally) due by as-of + run_window_days (and overdue ones), net of advances / debit balances of the same supplier.
Priority: 1 MSME (vendor master), 2 statutory / utilities, 3 overdue, 4 due in the window. Excluded, with the reason, when the
supplier or bill has an open hold-type finding (duplicate payment / bill, overbilling, rejection not debited, bank change, KYC).
FlowIQ only proposes: the finance head approves the list and the company pays.
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC19"
WHY = "payment run for approval"
RUN_LAST = True
HOLD_UC = {"UC4": "possible duplicate", "UC7": "bill does not match PO / receipt", "UC14": "rejected goods not debited", "UC21": "bank details changed - verify first",
           "UC22": "supplier KYC pending", "UC16": "freight bill under query", "UC20": "advance / excess with supplier", "UC15": "job-work quantity under query"}


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); win = int(U.get("run_window_days", 15)); inc_over = bool(U.get("include_overdue", True))
    bp = D["bills_payable"].copy()
    if bp.empty: return "Missing: bill-wise supplier balances not in the stored data"
    bp["o"] = bp["outstanding"].map(X.num); bp["due"] = pd.to_datetime(bp["due_date"], errors="coerce")
    asof = D["asof"]; end = asof + pd.Timedelta(days=win)
    bp = bp[(bp["o"] > 1) & ((bp["due"] <= end) | bp["due"].isna())]
    if not inc_over: bp = bp[bp["due"] > asof]
    # holds: a bank-detail change or a KYC issue holds the whole supplier; the other issues hold only the bill(s) concerned
    Ba = X.bills(D); vno = D["vouchers"].set_index("VOUCHERNUMBER")["voucher_key"].to_dict() if "VOUCHERNUMBER" in D["vouchers"] else {}
    bills_of = Ba[Ba["bill_type"] == "New Ref"].groupby("voucher_key")["bill_name"].apply(set).to_dict()
    hold_party, hold_bill = {}, {}
    for r in F.rows:
        uc = r["use_case"]
        if uc not in HOLD_UC or not r.get("party"): continue
        if uc in ("UC21", "UC22"): hold_party.setdefault(r["party"], set()).add(f"{uc}: {HOLD_UC[uc]}"); continue
        for v in str(r.get("voucher_refs", "")).split(","):
            for b in bills_of.get(vno.get(v.strip(), ""), set()) | {v.strip()}:
                if b: hold_bill.setdefault((r["party"], b), set()).add(f"{uc}: {HOLD_UC[uc]}")
    msme = set()
    V = X.register(ctx.cid, "vendor_master")
    if V is not None:
        cv, cm = X.col(V, "vendor", "supplier"), X.col(V, "msme")
        if cv and cm: msme = {str(r[cv]).strip() for _, r in V.iterrows() if re.match(r"(?i)micro|small", str(r[cm]))}
    stat = r"(?i)bijli|electric|power|nigam|board|municipal|gst|tds|epf|esic|insurance"
    neg = D["bills_payable"].copy(); neg["o"] = neg["outstanding"].map(X.num); adv = neg[neg["o"] < 0].groupby("party")["o"].sum().abs().to_dict()
    rows, pay_tot, held_tot = [], 0.0, 0.0
    for r in bp.sort_values("due").itertuples():
        pr = 1 if r.party in msme else 2 if re.search(stat, r.party) else 3 if (pd.notna(r.due) and r.due <= asof) else 4
        hl = hold_party.get(r.party, set()) | hold_bill.get((r.party, str(r.bill_ref)), set())
        status = "Hold - " + "; ".join(sorted(set(hl))) if hl else "Pay"
        if hl: held_tot += r.o
        else: pay_tot += r.o
        rows.append([pr, r.party, r.bill_ref, str(r.due.date()) if pd.notna(r.due) else "no due date", inr(r.o), status])
    for p, a in adv.items():
        if any(x[1] == p and x[5] == "Pay" for x in rows):
            rows.append([5, p, "advance / debit with supplier", "-", "-" + inr(a), "Adjust before paying"]); pay_tot -= a
    rows.sort(key=lambda x: (x[0], x[3]))
    bank = X.ledgers_in(D, "Bank Accounts"); tb = D["trial_balance"]
    bal = -tb[tb["ledger"].isin(bank)]["closing"].map(X.num).sum() if not tb.empty else 0.0
    labels = {1: "1 MSME", 2: "2 Statutory / utility", 3: "3 Overdue", 4: "4 Due in window", 5: "Adjust"}
    out = [[labels[x[0]]] + x[1:] for x in rows]
    F.add(ID, f"Payment run {asof.date()} to {end.date()}: {sum(1 for x in rows if x[5] == 'Pay')} bill(s) ₹{inr(pay_tot)} to pay, {sum(1 for x in rows if x[5].startswith('Hold'))} held (₹{inr(held_tot)})",
          pay_tot, 0.0, "UC19.payment_run", "Proposed payment list for approval (nothing is paid by FlowIQ)",
          f"Bills due up to {end.date()} (overdue included); bank balance per books ₹{inr(bal)}; MSME first; holds from the other use cases' open findings",
          "Real-Tally + vendor master" if msme else "Real-Tally", "Finance head approves the run; the company makes the payments", f"UC19|{asof.date()}",
          party="Payment run", risk="working_capital", severity="medium", floor=0,
          extra=f"subtype=run;bank={round(bal, 2)};rows=" + X.enc_rows(out[:60]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "payment_run_approval", "Payment run for approval", X.who(x, "finance_head"), X.who(x, "accounts_payable"),
                 ["Priority", "Supplier", "Bill", "Due", "Amount ₹", "Proposed"], rows, f"Payment run for approval - {co}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nHeld bills have an open issue in the Action Hub. Please approve or change the list; AP makes the payments in the bank.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Run approved", "Run changed"], "List sent to the finance head", 2,
                 "Needs a person to finish (payments are made by the company)", "Payments for the approved bills appear in Tally")
    return A, X.checks(f), "Payment run proposal"
