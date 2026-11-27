"""
UC12 - Excess / emergency purchasing (P2P-05). Code is needed: stock cover has to be rebuilt day by day from every stock movement.

(a) Excess: a purchase received when the item's stock already covered more than excess_cover_days of consumption
    (consumption = outward movement in the previous 90 days). At stake = value of the quantity above the cover limit.
(b) Emergency: a purchase bill with items, no PO link and no receipt note (or a PO dated the same day), at a rate above the item's
    usual rate (median of the other purchases) by more than emergency_premium_pct. At stake = premium paid.
"""
import pandas as pd
from usecases import _lib as X

ID = "UC12"
WHY = "excess or emergency purchase"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); cover_lim = float(U.get("excess_cover_days", 60)); prem = float(U.get("emergency_premium_pct", 5)) / 100
    M = X.stock_moves(D)
    if M.empty: return "Missing: no item movements in Tally - stock cover not checked"
    op = X.opening_stock(D); rate = X.item_rate(D)
    inward = M[M["BASETYPE"].isin(["Receipt Note", "Purchase"]) & (M["q"] > 0)]
    out = M[(M["q"] < 0) & M["BASETYPE"].isin(["Stock Journal", "Sales", "Delivery Note"])]
    # stock journal transfers between godowns are not consumption: drop OUT lines whose voucher has an IN line of the same item
    sj = M[M["BASETYPE"] == "Stock Journal"]
    tr = sj.groupby(["voucher_key", "item"])["q"].agg(lambda s: (s > 0).any() and (s < 0).any())
    trk = {k for k, v in tr.items() if v}
    out = out[~out.apply(lambda r: (r["voucher_key"], r["item"]) in trk, axis=1)]
    n = 0; start = M["d"].min()
    for r in inward.itertuples():
        it = r.item
        hist = M[(M["item"] == it) & (M["d"] < r.d)]
        before = op.get(it, 0.0) + hist["q"].sum()
        cons = -out[(out["item"] == it) & (out["d"] < r.d) & (out["d"] >= r.d - pd.Timedelta(days=90))]["q"].sum()
        span = min(90, (r.d - start).days)          # early in the books there is less than 90 days of history
        if cons <= 0 or span < 30: continue
        daily = cons / float(span)
        cover_after = (before + r.q) / daily
        if cover_after <= cover_lim or before / daily > cover_lim: continue      # flag the purchase that pushes cover over the limit
        excess_q = before + r.q - cover_lim * daily
        val = excess_q * (r.rate or rate.get(it, 0))
        F.add(ID, f"{it}: {r.q:,.0f} received on {r.d.date()} when stock already covered {before / daily:.0f} days - now {cover_after:.0f} days of use",
              val, 0.0, "UC12.excess", "Bought more than the planned stock cover",
              f"Stock before {before:,.0f}; average use {daily:,.1f}/day (last 90 days); limit {cover_lim:.0f} days; {excess_q:,.0f} above the limit (₹{inr(val)} of working capital)",
              "Real-Tally", "Procurement review; stop further orders until stock is back within cover", f"UC12|excess|{r.voucher_key}|{it}",
              party=r.PARTYLEDGERNAME, item=it, vouchers=str(r.VOUCHERNUMBER), risk="working_capital",
              extra=f"subtype=excess;keys={r.voucher_key};impact_basis=not estimated;rows=" + X.enc_rows([[it, f"{before:,.0f}", f"{r.q:,.0f}", f"{daily:,.1f}", f"{cover_after:.0f}", f"{excess_q:,.0f}"]]))
        n += 1
    # (b) emergency purchases
    P = X.items(D, "Purchase"); PO = X.vlive(D, "Purchase Order")
    po_dates = dict(zip(PO["VOUCHERNUMBER"].astype(str), PO["d"]))
    for vk, g in P.groupby("voucher_key"):
        r0 = g.iloc[0]
        linked_po = [o for o in g["order_no"] if o]
        same_day = any(po_dates.get(o) is not None and po_dates[o].date() == r0["d"].date() for o in linked_po)
        if (linked_po and not same_day) or any(g["tracking_no"] != ""): continue
        for r in g.itertuples():
            others = P[(P["item"] == r.item) & (P["voucher_key"] != vk) & (P["rate"] > 0) & (P["d"] <= r.d) & (P["d"] >= r.d - pd.Timedelta(days=90))]
            if len(others) < 2: continue
            usual = others["rate"].median()
            if r.rate <= usual * (1 + prem): continue
            extra = (r.rate - usual) * r.actual_qty
            F.add(ID, f"{r.item}: emergency purchase from {r.PARTYLEDGERNAME} on {r.d.date()} at ₹{r.rate:,.2f} vs usual ₹{usual:,.2f} - no PO / receipt note",
                  extra, 0.0, "UC12.emergency", "Unplanned purchase without a PO at a premium rate",
                  f"{r.actual_qty:,.0f} {r.item} at ₹{r.rate:,.2f}; usual (median of {len(others)} other purchases in the last 90 days) ₹{usual:,.2f}; premium ₹{inr(extra)}"
                  + ("; PO dated the same day" if same_day else "; no PO and no receipt note") + (f"; narration: {str(r.NARRATION)[:80]}" if str(r.NARRATION) else ""),
                  "Real-Tally", "Procurement exception note; review planning so the item is ordered in time", f"UC12|emerg|{vk}|{r.item}",
                  party=r.PARTYLEDGERNAME, item=r.item, vouchers=str(r.VOUCHERNUMBER), risk="leakage",
                  extra=f"subtype=emergency;keys={vk};impact_basis=premium over usual rate;rows=" + X.enc_rows([[r.item, f"{r.actual_qty:,.0f}", f"₹{r.rate:,.2f}", f"₹{usual:,.2f}", f"₹{inr(extra)}"]]))
            n += 1
    return ""


def prepare(f, x):
    sub = x["sub"]; rows = X.dec_rows(sub(f, "rows")); co = x["co"]
    if sub(f, "subtype") == "excess":
        cols = ["Item", "Stock before", "Received", "Use per day", "Cover after (days)", "Above limit"]
        txt = "was bought although stock already covered the planned days of consumption"
    else:
        cols = ["Item", "Quantity", "Rate paid", "Usual rate", "Premium"]
        txt = "was bought urgently without a purchase order at a premium rate"
    A = X.action(x, "procurement_exception", "Procurement exception note (internal)", X.who(x, "purchase_head"), X.who(x, "finance_head", "production_head"), cols, rows,
                 f"Procurement exception: {f.item} ({f.party})",
                 f"Hi,\n\n{f.item} {txt}:\n{{TABLE}}\n\nPlease record the reason and the corrective step (planning, reorder level, supplier lead time).\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Reason recorded", "Planning to be corrected"], "Note sent to the purchase head", 14,
                 "Needs a person to finish (purchase head explains)", "The reason is recorded, or later purchases follow the plan")
    return A, X.checks(f), "Purchase outside the plan"
