"""
UC55 - Society collections reconciliation (housing society). Code is needed: every resident-app payment, gateway settlement,
bank credit and Tally receipt is matched one to one.

Checks (each runs only when its registers are there; otherwise it is reported as Missing):
  pg_unsettled            payment successful in the resident app, no gateway settlement after pg_settlement_days
  pg_refunded_receipted   refunded at the gateway, but the Tally receipt still stands (member's dues understated)
  net_booked              Tally receipt booked at the net settled amount (gateway fee charged to the member)
  unidentified_matched    receipt parked in the suspense ledger whose remitter matches a resident - allocate it
  unidentified_unmatched  receipt in suspense with no matching resident - ask the bank for the remitter
  cash_not_in_books       cash collected per the resident app with no Tally receipt carrying its number
  double_payment          member ledger in advance after the same bill was paid twice within double_pay_window_days
Data: Tally (member ledgers, receipts, suspense ledger); registers society_payments, gateway_settlement, residents_register.
"""
import re
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC55"
WHY = "collection not matched"
LABEL = "Collections"
ONLINE = r"(?i)upi|card|net ?bank|wallet|gateway|online"


def _receipts(D):
    """{transaction / reference id: voucher row} for live Tally receipts (reference field or an id in the narration)."""
    v = X.vlive(D, "Receipt"); out = {}
    for r in v.itertuples():
        for t in [str(r.REFERENCE).strip()] + re.findall(r"\b[A-Z]{2,5}\d{6,}\b", str(r.NARRATION)):
            if t and t not in out: out[t] = r
    return out


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID); asof = S["asof"]
    if not S["members"]: return "Not applicable: no member ledgers (Sundry Debtors) in Tally"
    L = D["L_live"]; mem = set(S["members"]); rc = _receipts(D)
    member_credit = L[L["ledger"].isin(mem) & (L["a"] > 0)].groupby("voucher_key")["a"].sum().to_dict()
    pay = Y.need_or(ctx, F, ID, "resident app / ERP payments report", "society_payments")
    if pay is not None:
        ct, cd, cf, ca, cm, cs, crf = (Y.c(pay, "transaction_id", "txn_id", "transaction", "receipt_no"), Y.c(pay, "date"), Y.c(pay, "flat", "unit"),
                                       Y.c(pay, "amount"), Y.c(pay, "mode", "payment_mode"), Y.c(pay, "status"), Y.c(pay, "refund_date", "refunded_on"))
        P = pd.DataFrame({"t": pay[ct].astype(str).str.strip(), "d": pay[cd].map(Y.todate), "flat": pay[cf].astype(str), "amt": pay[ca].map(Y.n),
                          "mode": pay[cm].astype(str) if cm else "", "st": pay[cs].astype(str) if cs else "Success", "rf": pay[crf].astype(str) if crf else ""})
        # (a) successful online payments with no settlement
        st = Y.reg(ctx, "gateway_settlement")
        if st is None: Y.need(ctx, F, ID, "payment-gateway settlement report", "gateway_settlement")
        else:
            stt = Y.c(st, "transaction_id", "txn_id", "transaction"); sref = Y.c(st, "refund"); sutr = Y.c(st, "settlement_utr", "utr", "settlement_ref")
            sd = Y.c(st, "settlement_date", "date")
            settled = set(st[stt].astype(str).str.strip())
            last_settle = st[sd].map(Y.todate).max() if sd else asof
            days = int(U.get("pg_settlement_days", 3))
            on = P[P["mode"].str.contains(ONLINE) & P["st"].str.match(r"(?i)success") & ~P["t"].isin(settled) & ((asof - P["d"]).dt.days > days)]
            for r in on.itertuples():
                age = (asof - r.d).days; tv = rc.get(r.t)
                Y.add(F, ctx, ID, "pg_unsettled", f"Payment {r.t} ({r.flat}) ₹{inr(r.amt)} successful on {r.d:%d-%b-%Y}, not settled by the gateway after {age} days",
                      r.amt, r.amt, "Gateway did not remit a successful payment",
                      f"Resident app: success on {r.d.date()}; gateway settlement report (to {last_settle.date() if pd.notna(last_settle) else '-'}) has no row for it; "
                      f"Tally receipt: {tv.VOUCHERNUMBER if tv is not None else 'none'}; settlement terms are T+{days}", "Resident app + gateway report + Tally",
                      "Raise a claim with the payment gateway with the transaction id", r.t, party=Y.member_of(S, r.flat) or "Payment gateway", flat=r.flat,
                      vouchers=tv.VOUCHERNUMBER if tv is not None else "", cols=["Transaction", "Date", "Flat", "Amount ₹"], rows=[[r.t, str(r.d.date()), r.flat, inr(r.amt)]],
                      severity="medium", risk="leakage")
            # (b) refunded at the gateway, receipt in Tally not reversed
            refunded = P[P["st"].str.contains(r"(?i)refund")]
            nv = X.vlive(D, "Journal", "Payment", "Credit Note")
            for r in refunded.itertuples():
                tv = rc.get(r.t)
                if tv is None: continue
                rev = nv[nv["NARRATION"].astype(str).str.contains(re.escape(r.t)) & (nv["d"] >= tv.d)]
                if len(rev): continue
                s_ = st[st[stt].astype(str).str.strip() == r.t]
                ref_amt = s_[sref].map(Y.n).sum() if sref and len(s_) else 0.0
                mled = Y.member_of(S, r.flat) or ""
                Y.add(F, ctx, ID, "pg_refunded_receipted", f"{r.flat}: payment {r.t} refunded{(' on ' + r.rf) if r.rf and r.rf != 'nan' else ''} but Tally still shows ₹{inr(r.amt)} received",
                      r.amt, 0.0, "Gateway refund not reversed in the books",
                      f"Tally receipt {tv.VOUCHERNUMBER} ({tv.d.date()}) credits the member; the gateway settlement deducted ₹{inr(ref_amt)} as a refund"
                      + (f" in {s_[sutr].iloc[0]}" if sutr and len(s_) else "") + ". The member's dues in Tally are understated by this amount.",
                      "Resident app + gateway report + Tally", f"Reverse the receipt: Dr {mled or 'member'} / Cr gateway clearing ₹{inr(r.amt)}", r.t,
                      party=mled, flat=r.flat, vouchers=tv.VOUCHERNUMBER, severity="high", risk="control_violation",
                      cols=["Transaction", "Tally receipt", "Receipt date", "Amount ₹"], rows=[[r.t, tv.VOUCHERNUMBER, str(tv.d.date()), inr(r.amt)]])
        # (c) receipts booked at the net settled amount
        nb = []
        for r in P[P["st"].str.match(r"(?i)success")].itertuples():
            tv = rc.get(r.t)
            if tv is None: continue
            got = member_credit.get(tv.voucher_key)
            if got is not None and r.amt - got > 0.5 and r.amt - got < 0.05 * r.amt: nb.append((r, tv, round(r.amt - got, 2)))
        if nb:
            tot = round(sum(z[2] for z in nb), 2)
            Y.add(F, ctx, ID, "net_booked", f"{len(nb)} receipts booked at the net settled amount - members short-credited ₹{inr(tot)}", tot, 0.0,
                  "The gateway's net settlement was keyed as the receipt; the fee is the society's cost, not the member's",
                  f"For each payment the Tally receipt is lower than the amount the member paid by the gateway fee + GST; {len(nb)} receipts "
                  f"({min(z[0].d for z in nb):%b-%Y} to {max(z[0].d for z in nb):%b-%Y}). Members' ledgers show a small balance they do not owe.",
                  "Resident app + Tally", "Correct each receipt to the gross amount and book the fee to gateway charges", "all", party="Members (various)",
                  vouchers=", ".join(z[1].VOUCHERNUMBER for z in nb[:6]), severity="medium", risk="control_violation",
                  cols=["Flat", "Transaction", "Paid ₹", "Booked ₹", "Short ₹"], rows=[[z[0].flat, z[0].t, inr(z[0].amt), f"{z[0].amt - z[2]:,.2f}", f"{z[2]:,.2f}"] for z in nb])
        # (e) cash collected, not in the books
        tally_text = " ".join(X.vlive(D, "Receipt", "Contra", "Journal")[["REFERENCE", "NARRATION"]].astype(str).agg(" ".join, axis=1))
        for r in P[P["mode"].str.contains(r"(?i)cash")].itertuples():
            if r.t and r.t in tally_text: continue
            Y.add(F, ctx, ID, "cash_not_in_books", f"Cash ₹{inr(r.amt)} collected from {r.flat} on {r.d:%d-%b-%Y} (receipt {r.t}) is not in Tally",
                  r.amt, r.amt, "Cash receipt issued but not accounted", "Resident app shows the member as paid in cash; no Tally receipt or journal carries this receipt number",
                  "Resident app + Tally", "Treasurer to count the cash and reconcile the estate-office cash book today", r.t, party="Estate office cash", flat=r.flat,
                  severity="critical", risk="fraud_risk", cols=["Receipt", "Date", "Flat", "Amount ₹"], rows=[[r.t, str(r.d.date()), r.flat, inr(r.amt)]])
    # (d) receipts parked in suspense
    sus = [l for l in D["lp"] if re.search(S["C"]["suspense_ledger_regex"], l)]
    if sus:
        res = Y.reg(ctx, "residents_register"); names = {}
        if res is None: Y.need(ctx, F, ID, "residents register (flat, owner and tenant names)", "residents_register")
        else:
            cf = Y.c(res, "flat")
            for k in [c_ for c_ in res.columns if re.search(r"(owner|tenant|resident|member)_?name|^name$", c_)]:
                for fl, nm in zip(res[cf], res[k]):
                    if str(nm).strip(): names[re.sub(r"\s+", " ", str(nm).upper().strip())] = str(fl)
        V = D["vouchers"].drop_duplicates("voucher_key").set_index("voucher_key")
        SL = L[L["ledger"].isin(sus) & (L["a"] > 0)]
        held = {}
        for r in SL.itertuples():
            nar = str(V.at[r.voucher_key, "NARRATION"]) if r.voucher_key in V.index else ""; ref = str(V.at[r.voucher_key, "REFERENCE"]) if r.voucher_key in V.index else ""
            m = re.search(r"\(([^)]+)\)", nar) or re.search(r"(?i)(?:from|by)\s+([A-Z][A-Za-z .&]+?)(?:\s+(?:for|ref|utr|neft|$))", nar)
            nm = re.sub(r"\s+", " ", m.group(1).upper().strip()) if m else ""
            fl = names.get(nm); vno = S["vno"].get(r.voucher_key, "")
            if fl:
                held[Y.fk(fl)] = held.get(Y.fk(fl), 0) + r.a
                mled = Y.member_of(S, fl) or ""
                p = Y.position(D, S, mled, r.d) if mled else {"open": []}
                Y.add(F, ctx, ID, "unidentified_matched", f"Receipt ₹{inr(r.a)} of {r.d:%d-%b-%Y} in suspense matches {fl} ({nm.title()}) - allocate it to the member",
                      r.a, 0.0, "Bank transfer without the flat number was parked in suspense and never cleared",
                      f"Narration '{nar[:90]}'. The remitter's name is a resident of {fl} in the residents register; the flat had ₹{inr(sum(b['open'] for b in p['open']))} open in Tally that day.",
                      "Tally + residents register", f"Journal: Dr {sus[0]} / Cr {mled or fl} ₹{inr(r.a)}", ref or vno, party=mled, flat=fl, vouchers=vno,
                      severity="medium", risk="control_violation", cols=["Voucher", "Date", "Reference", "Remitter", "Amount ₹"], rows=[[vno, str(r.d.date()), ref, nm.title(), inr(r.a)]])
            else:
                Y.add(F, ctx, ID, "unidentified_unmatched", f"Receipt ₹{inr(r.a)} of {r.d:%d-%b-%Y} in suspense - remitter '{nm.title() or 'not stated'}' is not a known resident",
                      r.a, 0.0, "Remitter could not be identified", f"Narration '{nar[:90]}'. No owner or tenant name matches" if names else f"Narration '{nar[:90]}'",
                      "Tally" + (" + residents register" if names else ""), "Ask the bank for the remitter's account details; publish a notice to residents", ref or vno,
                      party="Unidentified remitter", vouchers=vno, severity="low", risk="control_violation",
                      cols=["Voucher", "Date", "Reference", "Remitter", "Amount ₹"], rows=[[vno, str(r.d.date()), ref, nm.title(), inr(r.a)]])
        F.status[f"{ID}_suspense_by_flat"] = held
    # (f) same bill paid twice -> advance on the member ledger
    win = int(U.get("double_pay_window_days", 10)); mina = float(U.get("advance_min_rs", 1000))
    for led in S["members"]:
        p = Y.position(D, S, led)
        if p["advance"] < mina: continue
        rec = sorted(p["receipts"], key=lambda z: z[0])
        pair = next(((a, b) for a, b in zip(rec, rec[1:]) if abs(a[1] - b[1]) < 0.5 and 0 < (b[0] - a[0]).days <= win), None)
        if not pair: continue                         # an advance with no repeated payment is a prepayment, not an issue
        fl = S["flat"][led]; v1, v2 = S["vno"].get(pair[0][2], ""), S["vno"].get(pair[1][2], "")
        Y.add(F, ctx, ID, "double_payment", f"{fl}: the same amount ₹{inr(pair[0][1])} paid twice ({pair[0][0]:%d-%b} and {pair[1][0]:%d-%b}) - ₹{inr(p['advance'])} now in advance",
              p["advance"], 0.0, "Member paid the same bill twice (app and bank transfer)",
              f"Receipts {v1} and {v2} of ₹{inr(pair[0][1])} {(pair[1][0] - pair[0][0]).days} days apart; the ledger is ₹{inr(p['advance'])} in advance.",
              "Tally", "Tell the member: adjust against the next bills or refund on request", led, party=led, flat=fl, vouchers=f"{v1}, {v2}", severity="low",
              risk="working_capital", cols=["Receipt", "Date", "Amount ₹"], rows=[[v1, str(pair[0][0].date()), inr(pair[0][1])], [v2, str(pair[1][0].date()), inr(pair[1][1])]])
    return ""


SPECS = {
    "pg_unsettled": dict(type="gateway_claim", label="Gateway settlement claim", to="accountant", cc=["treasurer"], ask="Raise the claim with the payment gateway (transaction id above) and confirm when it is credited.",
                         responses=["Claim raised", "Settled - credit found"], days=3, closure="The settlement appears in the gateway report / bank"),
    "pg_refunded_receipted": dict(type="receipt_correction", label="Reverse refunded receipt", to="accountant", cc=["treasurer"], ask="Reverse the receipt in Tally so the member's dues are correct.",
                                  responses=["Reversed in Tally", "Refund was cancelled - receipt stands"], days=3, closure="A reversing entry for the transaction is in Tally"),
    "net_booked": dict(type="receipt_correction", label="Correct receipts to the gross amount", to="accountant", cc=["treasurer"], ask="Correct each receipt to the amount the member paid and book the fee to gateway charges.",
                       responses=["Corrected in Tally", "Not an issue - reason recorded"], days=5, closure="The member ledgers no longer show the small balances"),
    "unidentified_matched": dict(type="allocation", label="Allocate receipt from suspense", to="accountant", cc=["treasurer"], ask="Confirm the remitter with the member and pass the allocation journal.",
                                 responses=["Allocated in Tally", "Not this member - reason recorded"], days=3, closure="The suspense entry is cleared to the member ledger"),
    "unidentified_unmatched": dict(type="bank_query", label="Identify remitter", to="accountant", cc=["treasurer"], ask="Ask the bank for the remitter's account details and publish a notice to residents.",
                                   responses=["Remitter identified", "Still unidentified"], days=7, closure="The suspense entry is cleared"),
    "cash_not_in_books": dict(type="cash_inquiry", label="Cash collected, not in books", to="treasurer", cc=["president"], ask="Count the estate-office cash, match the receipt book and account for this cash today.",
                              responses=["Cash deposited and booked", "Receipt cancelled - reason recorded"], days=2, closure="A receipt / deposit with this number is in Tally"),
    "double_payment": dict(type="advance_adjust", label="Member paid twice", to="party", cc=["accountant"], ask="Your payment was received twice. We will adjust the extra amount against your next bills unless you ask for a refund.",
                           responses=["Adjust against next bills", "Refund requested"], days=7, closure="The advance is adjusted or refunded"),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["pg_unsettled"]), LABEL)
