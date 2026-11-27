"""
UC30 - Inventory valuation and NRV (R2R-06). Code is needed: every stock item's cost is compared with its realisable price and use.

Closing stock and last movement from the stored stock summary (Tally). Cost = book rate (opening / standard / last purchase).
  (a) below NRV: NRV = latest realisable price in the company's NRV list (evidence type nrv_list), else the latest sale rate in Tally
      in the last 90 days; write-down = (cost - NRV) x quantity;
  (b) non-moving: no outward movement for non_moving_days (or none since the opening); provision at NRV list price when given,
      else not estimated (owner decides);
  (c) slow-moving: stock above slow_cover_months of the last 90 days' use.
"""
import pandas as pd
from usecases import _lib as X

ID = "UC30"
WHY = "stock above realisable value / not moving"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); nm = int(U.get("non_moving_days", 180)); sm = float(U.get("slow_cover_months", 6))
    S = D["stock_summary"]
    if S.empty: return "Missing: stock summary not in the stored data"
    rate = X.item_rate(D); asof = D["asof"]
    N = X.register(ctx.cid, "nrv_list"); nrv = {}
    if N is not None:
        ci, cp, cb = X.col(N, "item"), X.col(N, "latest_realisable", "realisable", "nrv", "price"), X.col(N, "basis")
        nrv = {str(r[ci]).strip(): (X.num(r[cp]), str(r[cb]) if cb else "NRV list") for _, r in N.iterrows()}
    sales = X.items(D, "Sales"); sales = sales[(sales["rate"] > 0) & (sales["d"] >= asof - pd.Timedelta(days=90))]
    last_sale = sales.sort_values("d").groupby("item").last()
    M = X.stock_moves(D); outw = M[(M["q"] < 0) & M["BASETYPE"].isin(["Stock Journal", "Sales", "Delivery Note", "Debit Note"])]
    use90 = outw[outw["d"] >= asof - pd.Timedelta(days=90)].groupby("item")["q"].sum().abs()
    last_out = outw.groupby("item")["d"].max()
    for r in S.itertuples():
        q = X.num(r.closing_qty); it = r.item
        if q <= 0.001: continue
        c = rate.get(it, 0); val = q * c
        if it in nrv: nv, basis = nrv[it]
        elif it in last_sale.index: nv, basis = float(last_sale.loc[it, "rate"]), f"latest sale {last_sale.loc[it, 'd'].date()}"
        else: nv, basis = None, ""
        if nv is not None and nv < c:
            wd = (c - nv) * q
            F.add(ID, f"{it}: {q:,.0f} at cost ₹{c:,.2f} vs realisable ₹{nv:,.2f} - write-down ₹{inr(wd)}", wd, wd, "UC30.below_nrv",
                  "Stock valued above net realisable value", f"Cost ₹{c:,.2f}; NRV ₹{nv:,.2f} ({basis}); quantity {q:,.0f}", "Real-Tally" + (" + NRV list" if it in nrv else ""),
                  "Provision / write-down for the owner's decision", f"UC30|nrv|{it}", item=it, risk="leakage",
                  extra="subtype=nrv;rows=" + X.enc_rows([[it, f"{q:,.0f}", f"{c:,.2f}", f"{nv:,.2f}", inr(val), inr(wd), basis]]))
            continue
        lo = last_out.get(it); days = (asof - lo).days if pd.notna(lo) else None
        if lo is None or (days is not None and days > nm):
            F.add(ID, f"{it}: {q:,.0f} (₹{inr(val)}) with no outward movement " + (f"for {days} days" if days else "since the opening"), val, 0.0, "UC30.non_moving",
                  "Non-moving stock - obsolescence risk", f"Last outward {lo.date() if lo is not None and pd.notna(lo) else 'none in the period'}; cost ₹{c:,.2f}",
                  "Real-Tally", "Decide: use, sell, return or provide", f"UC30|nonmoving|{it}", item=it, risk="working_capital",
                  extra="subtype=nonmoving;impact_basis=not estimated;rows=" + X.enc_rows([[it, f"{q:,.0f}", f"{c:,.2f}", "-", inr(val), "-", "no movement"]]))
            continue
        u = use90.get(it, 0.0)
        if u > 0 and q > u / 3 * sm:
            months = q / (u / 3)
            F.add(ID, f"{it}: {q:,.0f} in stock = {months:.0f} months of use (₹{inr(val)})", val - (u / 3 * sm) * c, 0.0, "UC30.slow_moving",
                  "Slow-moving stock above the cover limit", f"Use last 90 days {u:,.0f}; limit {sm:.0f} months", "Real-Tally", "Stop buying; plan consumption / sale",
                  f"UC30|slow|{it}", item=it, risk="working_capital",
                  extra="subtype=slow;impact_basis=value above the cover limit;rows=" + X.enc_rows([[it, f"{q:,.0f}", f"{c:,.2f}", "-", inr(val), "-", f"{months:.0f} months"]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "inventory_provision", "Inventory provision decision", X.who(x, "finance_head"), X.who(x, "production_head", "accountant"),
                 ["Item", "Quantity", "Cost ₹", "Realisable ₹", "Book value ₹", "Write-down ₹", "Basis"], rows, f"Stock valuation: {f.item}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease decide the provision / disposal. The accountant books the write-down after your approval.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Provide / write down", "Sell / dispose", "Keep - will be used"], "Sent to the finance head", 14, "Needs a person to finish (owner decides)", "The decision is recorded")
    return A, X.checks(f), "Stock value at risk"
