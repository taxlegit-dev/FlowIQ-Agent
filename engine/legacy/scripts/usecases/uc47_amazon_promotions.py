"""
UC47 - Amazon promotions, deals and coupon fees (marketplace operations; switched on per company, like UC9).

Code is needed: every deal / coupon fee in the Amazon transactions is matched to the deal or coupon it belongs to and priced
against the company's promotion fee terms.
Data (scripts/amazon_ops.py): Deals report, Coupons performance report, Payments > Transactions (service fees and adjustments),
Promotion fee terms (company record).
  (a) deal fee: what Amazon charged for each deal (transactions, or the deals report when the charge is not in the transactions
      file) less any refund, against the fee that is due - the fee in the terms if the deal ran, nil if it was cancelled /
      suppressed before it ran (0 units sold). The excess is a claim.
  (b) coupon fee: redemption fees charged less refunds, against redemptions x fee per redemption in the terms.
Each excess above min_finding_rs becomes a claim to raise with Amazon Seller Support; it closes by itself when the refund
appears in the next transactions download.
"""
import re
import amazon_ops as AO

ID = "UC47"
WHY = "Amazon deal / coupon fee not due"


def _terms(T):
    """Fee incl. GST per promotion type, from the company's promotion fee terms (columns: promotion, fee excl GST, GST %)."""
    out = {}
    if T is None: return out
    for r in T.to_dict("records"):
        v = list(r.values())
        out[str(v[0]).strip().lower()] = round(AO.num(v[1]) * (1 + AO.num(v[2]) / 100), 2)
    return out


def detect(D, F, ctx):
    from common import inr
    T = ctx.thresholds(ID); tol = float(T.get("tol_rs", 1)); floor = float(T.get("min_finding_rs", 100))
    R = AO.load(ctx.cid, T, ["deals", "coupons", "txn", "promo_terms"])
    if R["deals"] is None and R["coupons"] is None: return AO.missing(F, ID, R["_missing"])
    terms = _terms(R["promo_terms"])
    tx = R["txn"]
    def lines(ref):
        if tx is None: return 0.0, 0.0, []
        m = tx[tx["description"].astype(str).str.contains(re.escape(ref))]
        a = m["total"].map(AO.num).astype(float)
        return round(-a[a < 0].sum(), 2), round(a[a > 0].sum(), 2), [f"{r['date/time'][:11]} {r['description']} ₹{inr(AO.num(r['total']))}" for _, r in m.iterrows()]
    n = 0
    if R["deals"] is not None:
        for r in R["deals"].to_dict("records"):
            did = r.get("Deal ID", ""); kind = r.get("Deal Type", ""); st = r.get("Status", ""); units = AO.num(r.get("Units Sold"))
            ch, rf, ev = lines(did)
            if not ev: ch = AO.num(r.get("Deal Fee Charged (INR)"))
            ran = units > 0 or not re.search(r"cancel|suppress", st, re.I)
            due = terms.get(kind.strip().lower()) if ran else 0.0
            if due is None: F.status[f"{ID}_review"] = f"No fee in the promotion fee terms for '{kind}' - deal {did} not checked"; continue
            excess = round(ch - rf - due, 2)
            n += 1
            if excess <= tol: continue
            why = ("Fee charged for a deal that did not run (" + st + ", 0 units sold)") if not ran else f"Fee charged ₹{inr(ch)} against ₹{inr(due)} due for one {kind}"
            title = (f"Deal fee for a deal that did not run: {did} ({r.get('SKU', '')})" if not ran else f"Deal fee charged more than once: {did} ({r.get('SKU', '')})")
            F.add(ID, title, excess, excess, "UC47.deal_fee", why,
                  f"{kind} {did} on {r.get('SKU', '')}, {r.get('Start', '')} to {r.get('End', '')}: status {st}, {units:.0f} units sold. Charged ₹{inr(ch)}"
                  + (f" ({'; '.join(ev)})" if ev else f" (deals report, {AO.report_date(R['_file'].get('deals')).date() if AO.report_date(R['_file'].get('deals')) is not None else ''})")
                  + f"; refunded ₹{inr(rf)}; due per the fee terms ₹{inr(due)}", "Amazon reports + fee terms",
                  "Raise a case with Amazon Seller Support for the refund of the deal fee", f"UC47|deal|{did}",
                  severity="medium", risk="leakage", party="Amazon · Deals", item=r.get("SKU", ""), vouchers=did, floor=floor,
                  extra=AO.enc({"kind": "claim", "ref": did, "what": kind, "sku": r.get("SKU", ""), "status": st, "units": units, "charged": ch, "refunded": rf, "due": due}))
    if R["coupons"] is not None:
        fee1 = terms.get("coupon")
        for r in R["coupons"].to_dict("records"):
            cpn = r.get("Coupon ID", ""); red = AO.num(r.get("Redemptions"))
            ch, rf, ev = lines(cpn)
            if not ev: ch = AO.num(r.get("Redemption Fee Charged (INR)"))
            if fee1 is None: F.status[f"{ID}_review"] = "No coupon fee in the promotion fee terms - coupons not checked"; break
            due = round(red * fee1, 2); excess = round(ch - rf - due, 2)
            n += 1
            if excess <= tol: continue
            billed = AO.num(r.get("Redemptions Billed")) or (ch / fee1 if fee1 else 0)
            F.add(ID, f"Coupon fee above the redemptions: {cpn} ({r.get('SKU', '')})", excess, excess, "UC47.coupon_fee",
                  f"Redemption fee billed for {billed:.0f} redemptions; the coupon report shows {red:.0f}",
                  f"Coupon {cpn} ({r.get('Discount', '')}) {r.get('Start', '')} to {r.get('End', '')}: {red:.0f} redemptions x ₹{fee1:,.2f} = ₹{inr(due)} due; charged ₹{inr(ch)}"
                  + (f" ({'; '.join(ev)})" if ev else "") + f"; refunded ₹{inr(rf)}", "Amazon reports + fee terms",
                  "Raise a case with Amazon Seller Support for the refund of the excess coupon fee", f"UC47|coupon|{cpn}",
                  severity="low", risk="leakage", party="Amazon · Coupons", item=r.get("SKU", ""), vouchers=cpn, floor=floor,
                  extra=AO.enc({"kind": "claim", "ref": cpn, "what": "Coupon", "sku": r.get("SKU", ""), "redemptions": red, "billed": billed, "charged": ch, "refunded": rf, "due": due}))
    F.status[f"{ID}_kpi"] = {"deals_and_coupons_checked": n, "source": R["_file"]}
    if R["_missing"]: AO.missing(F, ID, R["_missing"])
    return ""


def prepare(f, x):
    d = AO.dec(f); inr = x["inr"]
    rows = [[d.get("ref", ""), d.get("what", ""), d.get("sku", ""), inr(d.get("charged", 0)), inr(d.get("refunded", 0)), inr(d.get("due", 0)), inr(float(f.amount_at_stake or 0))]]
    A = AO.claim_action(x, f, d, "Amazon claim (Seller Support case)", f"Refund of ₹{inr(float(f.amount_at_stake or 0))} - {f.recommended_action.lower()}",
                        ["Deal / coupon", "Type", "SKU", "Charged ₹", "Refunded ₹", "Due ₹", "To claim ₹"], rows)
    from usecases import _lib as X
    return A, X.checks(f), f.root_cause_hypothesis
