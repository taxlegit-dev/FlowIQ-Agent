"""
UC49 - Amazon A-to-z Guarantee claims and chargebacks (marketplace operations; switched on per company, like UC9).

Code is needed: each claim is read with its deadline, the seller's response, Amazon's decision, the debit in the transactions
and the delivery evidence.
Data (scripts/amazon_ops.py): A-to-z Guarantee and chargeback claims report, Payments > Transactions (this month).
  (a) response due: an open claim on a seller-fulfilled (Easy Ship) order with no seller response and the response deadline
      within respond_within_days (or passed) - respond with the proof of delivery before Amazon decides against the seller.
  (b) debited, can be appealed: a claim decided against the seller (or debited) on a seller-fulfilled order the carrier shows
      as delivered - appeal with the invoice, proof of delivery / OTP.
  (c) FBA claim debited to the seller: for an order fulfilled by Amazon, A-to-z / chargebacks are Amazon's responsibility; a
      debit to the seller is claimed back.
A debit already reimbursed in the transactions (same claim ID, positive line) is not raised. Each item closes by itself when the
next download shows the claim decided in the seller's favour or the reimbursement.
"""
import re
import pandas as pd
import amazon_ops as AO

ID = "UC49"
WHY = "Amazon claim debit to defend or recover"


def detect(D, F, ctx):
    from common import inr, TODAY
    T = ctx.thresholds(ID); floor = float(T.get("min_finding_rs", 100)); win = int(T.get("respond_within_days", 3))
    R = AO.load(ctx.cid, T, ["claims", "txn"])
    if R["claims"] is None: return AO.missing(F, ID, R["_missing"])
    asof = AO.report_date(R["_file"]["claims"]) or pd.Timestamp(TODAY)
    tx = R["txn"]
    if tx is not None: tx = tx.copy(); tx["a"] = tx["total"].map(AO.num).astype(float)
    def paid_back(cid_):
        if tx is None: return 0.0
        return round(tx[tx["description"].astype(str).str.contains(re.escape(cid_)) & (tx["a"] > 0)]["a"].sum(), 2)
    n = 0
    for r in R["claims"].to_dict("records"):
        n += 1
        cl = r.get("Claim ID", ""); oid = r.get("Order ID", ""); fba = "fba" in str(r.get("Fulfilment", "")).lower() or "amazon" in str(r.get("Fulfilment", "")).lower()
        amt = AO.num(r.get("Claim Amount (INR)")); deb = AO.num(r.get("Debited (INR)")); dec = str(r.get("Decision", "")); resp = str(r.get("Seller Response", ""))
        carrier = str(r.get("Carrier Status", "")); due = pd.to_datetime(r.get("Response Due By"), errors="coerce")
        base = f"{r.get('Claim Type', '')} {cl}, order {oid} ({r.get('SKU', '')}, {r.get('Fulfilment', '')}): {r.get('Reason', '')}; claim ₹{inr(amt)}; filed {r.get('Filed On', '')}, response due {r.get('Response Due By', '')}; seller response: {resp}; decision: {dec or 'pending'}; debited ₹{inr(deb)} {r.get('Debited On', '')}; carrier: {carrier}"
        data = {"claim": cl, "type": r.get("Claim Type", ""), "order": oid, "sku": r.get("SKU", ""), "fulfilment": r.get("Fulfilment", ""), "reason": r.get("Reason", ""),
                "amount": amt, "debited": deb, "due": r.get("Response Due By", ""), "decision": dec, "carrier": carrier}
        if re.search(r"seller.s favour|withdrawn|closed", dec, re.I): continue
        back = paid_back(cl)
        if fba:
            if deb - back > 0.5:
                F.add(ID, f"FBA claim debited to the seller: {cl} (order {oid})", deb - back, deb - back, "UC49.fba_debit",
                      "Order fulfilled by Amazon - the claim is Amazon's responsibility, not the seller's", base + f"; reimbursed ₹{inr(back)}", "Amazon reports",
                      "Raise a case with Amazon Seller Support for the reimbursement of the FBA claim debit", f"UC49|fba|{cl}",
                      severity="medium", risk="leakage", party="Amazon · A-to-z and chargebacks", item=r.get("SKU", ""), vouchers=oid, floor=floor,
                      extra=AO.enc(dict(data, kind="claim", reimbursed=back)))
            continue
        if deb - back > 0.5 and re.search(r"deliver", carrier, re.I):
            F.add(ID, f"Claim debited on a delivered order - appeal: {cl} (order {oid})", deb - back, deb - back, "UC49.appeal",
                  "Amazon debited the seller although the carrier shows the order delivered" + (" - no response was sent by the deadline" if "not responded" in resp.lower() else ""),
                  base + f"; reimbursed ₹{inr(back)}", "Amazon reports", "Appeal the decision with the invoice and the proof of delivery / delivery OTP", f"UC49|appeal|{cl}",
                  severity="medium", risk="leakage", party="Amazon · A-to-z and chargebacks", item=r.get("SKU", ""), vouchers=oid, floor=floor,
                  extra=AO.enc(dict(data, kind="claim", reimbursed=back)))
        elif not deb and "not responded" in resp.lower() and pd.notna(due) and (due - asof).days <= win:
            F.add(ID, f"A-to-z claim to answer by {due.date()}: {cl} (order {oid})", amt, amt, "UC49.respond",
                  "Claim open with no seller response - Amazon decides against the seller if the deadline passes",
                  base, "Amazon reports", "Respond in Seller Central (Performance > A-to-z Guarantee claims) with the proof of delivery before the deadline", f"UC49|respond|{cl}",
                  severity="high", risk="leakage", party="Amazon · A-to-z and chargebacks", item=r.get("SKU", ""), vouchers=oid, floor=floor,
                  extra=AO.enc(dict(data, kind="respond")))
    F.status[f"{ID}_kpi"] = {"claims_checked": n, "as_of": str(asof.date())}
    if R["_missing"]: AO.missing(F, ID, R["_missing"])
    return ""


def prepare(f, x):
    from usecases import _lib as X
    d = AO.dec(f); inr = x["inr"]; co = x["co"]
    cols = ["Claim", "Type", "Order", "SKU", "Fulfilment", "Reason", "Due by", "Debited ₹", "Carrier"]
    rows = [[d.get("claim", ""), d.get("type", ""), d.get("order", ""), d.get("sku", ""), d.get("fulfilment", ""), d.get("reason", ""), d.get("due", ""), inr(d.get("debited", 0)), d.get("carrier", "")]]
    if d.get("kind") == "respond":
        A = X.action(x, "a2z_response", "A-to-z claim response", X.who(x, "accountant"), X.who(x, "finance_head"), cols, rows,
                     f"Urgent - answer the A-to-z claim by {d.get('due', '')}: {d.get('claim', '')}",
                     f"Hi,\n\nThe A-to-z claim below has no response yet:\n{{TABLE}}\n\nPlease respond in Seller Central (Performance > A-to-z Guarantee claims) "
                     f"before {d.get('due', '')} with the Easy Ship proof of delivery. If it passes unanswered, Amazon debits ₹{inr(d.get('amount', 0))}.\n\n"
                     f"Record when done: {{RESPOND}}\n\nFinance, {co}", ["Responded with proof of delivery", "Refund agreed with the buyer"], "Task sent to the accountant", 1,
                     "Closes by itself when the next download shows the claim decided in the seller's favour", "Amazon decides the claim in the seller's favour, or the decision is recorded")
        return A, X.checks(f), f.root_cause_hypothesis
    ask = "Reimbursement of the debit - the order was fulfilled by Amazon" if "FBA" in f.title else "Reversal of the debit on appeal - the order was delivered (proof attached)"
    return AO.claim_action(x, f, d, "Amazon claim (Seller Support case)", ask, cols, rows), X.checks(f), f.root_cause_hypothesis
