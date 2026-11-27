"""
UC14 - Quality rejection and debit-note tracking (P2P-07). Code is needed: each QC rejection is matched with the debit notes in Tally.

QC inward register (evidence type qc_register): receipt note, supplier, item, quantity rejected. For each rejection, debit notes
(Tally) for the same supplier and item within dn_window_days after the receipt note are netted. Not covered = rejected quantity
without a debit note; value at the receipt-note rate plus the GST on it (from the bill).
"""
import pandas as pd
from usecases import _lib as X

ID = "UC14"
WHY = "rejected goods not debited"


def detect(D, F, ctx):
    from common import inr
    Q = X.register(ctx.cid, "qc_register")
    if Q is None: return X.missing_reg(ctx, ID, "QC inward register (receipt note, supplier, item, qty rejected)", "qc_register")
    U = ctx.thresholds(ID); win = int(U.get("dn_window_days", 60))
    cg, cv, ci, cj, cd = X.col(Q, "grn", "receipt_note", "mrn"), X.col(Q, "vendor", "supplier", "party"), X.col(Q, "item"), X.col(Q, "qty_rejected", "rejected"), X.col(Q, "date")
    G = X.items(D, "Receipt Note").drop_duplicates(["VOUCHERNUMBER", "item"]).set_index(["VOUCHERNUMBER", "item"])
    DN = X.items(D, "Debit Note"); bills = X.items(D, "Purchase")
    gst = {}
    L = X.lines(D, "Purchase")
    for vk, g in L.groupby("voucher_key"):
        t = g[g["pg"] == "Duties & Taxes"]["a"].abs().sum(); base = g[g["pg"].isin(["Purchase Accounts"])]["a"].abs().sum()
        gst[vk] = t / base if base else 0.0
    gst_by_grn = {r.tracking_no: gst.get(r.voucher_key, 0.0) for r in bills.itertuples() if r.tracking_no}
    # a debit note is linked to the receipt note through the bill it is allocated against (bill carries the receipt note as Tracking No.)
    Ba = X.bills(D); dn_bill = Ba[Ba["BASETYPE"] == "Debit Note"].groupby("voucher_key")["bill_name"].apply(set).to_dict()
    bill_ref = {r.tracking_no: str(r.REFERENCE) for r in bills.itertuples() if r.tracking_no}
    used = {}
    rows_q = []
    for _, r in Q.iterrows():
        rj = X.num(r[cj])
        if rj > 0: rows_q.append(r)
    linked = {}
    for r in rows_q:
        grn, it, sup = str(r[cg]).strip(), str(r[ci]).strip(), str(r[cv]).strip(); ref = bill_ref.get(grn)
        for d in DN[(DN["PARTYLEDGERNAME"] == sup) & (DN["item"] == it)].itertuples():
            if ref and ref in dn_bill.get(d.voucher_key, set()):
                t = min(d.actual_qty - used.get(d.voucher_key, 0.0), X.num(r[cj]) - linked.get(grn, 0.0))
                if t > 0: used[d.voucher_key] = used.get(d.voucher_key, 0.0) + t; linked[grn] = linked.get(grn, 0.0) + t; linked[grn + "#refs"] = linked.get(grn + "#refs", "") + d.VOUCHERNUMBER + " "
    for r in rows_q:
        rj = X.num(r[cj])
        grn, it, sup = str(r[cg]).strip(), str(r[ci]).strip(), str(r[cv]).strip()
        gd = pd.to_datetime(r[cd], errors="coerce")
        rate = float(G.loc[(grn, it), "rate"]) if (grn, it) in G.index else 0.0
        dn = DN[(DN["PARTYLEDGERNAME"] == sup) & (DN["item"] == it) & (DN["d"] >= gd) & (DN["d"] <= gd + pd.Timedelta(days=win))]
        cov = linked.get(grn, 0.0); refs = linked.get(grn + "#refs", "").split()
        for d in (dn.itertuples() if cov < rj else []):
            left = d.actual_qty - used.get(d.voucher_key, 0.0)
            if left <= 0: continue
            t = min(left, rj - cov); used[d.voucher_key] = used.get(d.voucher_key, 0.0) + t; cov += t; refs.append(d.VOUCHERNUMBER)
            if cov >= rj: break
        gap = rj - cov
        if gap <= 0.001: continue
        val = gap * rate * (1 + gst_by_grn.get(grn, 0.0))
        F.add(ID, f"{sup}: {gap:,.0f} {it} rejected at QC on receipt note {grn} " + ("with no debit note" if not refs else f"- debit note covers only {cov:,.0f}"),
              val, val, "UC14.no_debit_note", "Rejected goods are still being paid for in full",
              f"QC {pd.Timestamp(gd).date() if pd.notna(gd) else ''}: {rj:,.0f} rejected" + (f" ({r.get(X.col(Q, 'remark'), '')})" if X.col(Q, "remark") else "")
              + f"; debit notes found: {', '.join(refs) or 'none'} within {win} days; value at ₹{rate:,.2f} + GST", "Real-Tally + QC register",
              "Debit-note request to the supplier; hold the rejected value from the next payment", f"UC14|{grn}|{it}", party=sup, item=it, vouchers=grn, risk="leakage",
              extra="impact_basis=rejected value not recovered;rows=" + X.enc_rows([[it, grn, f"{rj:,.0f}", f"{cov:,.0f}", f"{gap:,.0f}", f"{rate:,.2f}", inr(val)]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]; p = f.party
    A = X.action(x, "debit_note_request", "Debit-note request for rejected goods", [x["party_rcpt"](x["C"], p)], X.who(x, "accounts_payable", "purchase_head"),
                 ["Item", "Receipt note", "Rejected", "Debit note so far", "Balance", "Rate ₹", "Value ₹ (with GST)"], rows,
                 f"{co}: debit note for rejected material - {f.voucher_refs}",
                 f"Dear {p},\n\nMaterial received under our receipt note {f.voucher_refs} was rejected at quality inspection:\n{{TABLE}}\n\nPlease accept the debit note and collect the "
                 f"rejected material (or send replacement). The value is being held from the next payment.\nReply: {{RESPOND}}\n\nAccounts, {co}",
                 ["Debit note accepted", "Replacement will be sent", "Rejection disputed"], "Request sent; rejected value on hold", 10,
                 "Closes when a debit note for this item is booked in Tally", "A debit note for the balance quantity appears in Tally")
    return A, X.checks(f), "Rejected goods not debited to the supplier"
