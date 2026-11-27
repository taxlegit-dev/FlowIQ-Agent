"""
UC10 - Raw-material price variance (P2P-02). Code is needed: it compares every purchase item line in the books with the item's own price history.

From Tally item lines on purchase bills (rate per unit):
  (a) price increase: an item's rate in the latest purchases is above its earlier weighted-average rate by more than price_increase_pct;
      at stake = (new rate - earlier rate) x quantity bought at the new rate (facts only).
  (b) same item, two suppliers: within compare_window_days the item was bought from 2+ suppliers and the dearer one is above the
      cheapest by more than supplier_spread_pct; at stake = extra paid over the cheapest rate.
Debit notes / returns are not price changes and are ignored. Bills without item lines cannot be checked (reported).
"""
import pandas as pd
from usecases import _lib as X

ID = "UC10"
WHY = "raw-material price variance"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); inc = float(U.get("price_increase_pct", 5)) / 100; spread = float(U.get("supplier_spread_pct", 5)) / 100
    win = int(U.get("compare_window_days", 90))
    P = X.items(D, "Purchase")
    if P.empty: return "Missing: no item lines on purchase bills (bills entered in accounting mode) - price variance not checked"
    P = P[(P["rate"] > 0) & (P["actual_qty"] > 0)].copy()
    P["party"] = P["PARTYLEDGERNAME"]
    asof = D["asof"]; n = 0
    # (a) increase per item + supplier: first month(s) vs latest rate run
    for (it, sup), g in P.sort_values("d").groupby(["item", "party"]):
        if len(g) < 3: continue
        last_rate = g["rate"].iloc[-1]
        new = g[abs(g["rate"] - last_rate) < 0.005]
        start = new["d"].min()
        old = g[g["d"] < start]
        if old.empty: continue
        base = (old["rate"] * old["actual_qty"]).sum() / old["actual_qty"].sum()
        if last_rate <= base * (1 + inc): continue
        q = new["actual_qty"].sum(); extra = (last_rate - base) * q
        F.add(ID, f"{it}: rate up {100 * (last_rate / base - 1):.1f}% at {sup} (₹{last_rate:,.2f} from {start.date()} vs ₹{base:,.2f} earlier)",
              extra, 0.0, "UC10.price_increase", "Supplier price increase on a raw material",
              f"{len(new)} purchase(s) at ₹{last_rate:,.2f} since {start.date()} ({q:,.0f} {it}); earlier weighted average ₹{base:,.2f} on {old['actual_qty'].sum():,.0f}; extra paid ₹{inr(extra)}",
              "Real-Tally", "Price-review note to the purchase head; ask for the cost break-up / benchmark", f"UC10|inc|{it}|{sup}", party=sup, item=it,
              vouchers=",".join(new["VOUCHERNUMBER"].astype(str).tail(6)) if "VOUCHERNUMBER" in new else "", risk="leakage",
              extra=f"subtype=increase;keys=" + "|".join(new["voucher_key"].astype(str).tail(6)) + ";impact_basis=not estimated;rows=" +
                    X.enc_rows([["Earlier average", f"₹{base:,.2f}", f"{old['actual_qty'].sum():,.0f}", f"{old['d'].min().date()} to {old['d'].max().date()}"],
                                ["Current rate", f"₹{last_rate:,.2f}", f"{q:,.0f}", f"from {start.date()}"]]))
        n += 1
    # (b) same item, two suppliers in the window
    R = P[P["d"] >= asof - pd.Timedelta(days=win)]
    for it, g in R.groupby("item"):
        by = g.groupby("party").apply(lambda h: pd.Series({"rate": (h["rate"] * h["actual_qty"]).sum() / h["actual_qty"].sum(), "qty": h["actual_qty"].sum()}), include_groups=False)
        if len(by) < 2: continue
        lo = by["rate"].min(); cheap = by["rate"].idxmin()
        for sup, r in by.iterrows():
            if sup == cheap or r["rate"] <= lo * (1 + spread): continue
            extra = (r["rate"] - lo) * r["qty"]
            vv = g[g["party"] == sup]
            F.add(ID, f"{it}: bought from {sup} at ₹{r['rate']:,.2f} vs ₹{lo:,.2f} from {cheap} (last {win} days)", extra, 0.0, "UC10.supplier_spread",
                  "The same item bought at different rates from two suppliers",
                  f"{r['qty']:,.0f} at ₹{r['rate']:,.2f} from {sup}; cheapest {cheap} ₹{lo:,.2f}; extra ₹{inr(extra)}", "Real-Tally",
                  "Price-review note; confirm why the dearer source was used", f"UC10|spread|{it}|{sup}", party=sup, item=it,
                  vouchers=",".join(vv["VOUCHERNUMBER"].astype(str).tail(6)) if "VOUCHERNUMBER" in vv else "", risk="leakage",
                  extra=f"subtype=spread;keys=" + "|".join(vv["voucher_key"].astype(str).tail(6)) + ";impact_basis=not estimated;rows=" +
                        X.enc_rows([[s, f"₹{x['rate']:,.2f}", f"{x['qty']:,.0f}"] for s, x in by.sort_values("rate").iterrows()]))
            n += 1
    F.status[f"{ID}_kpi"] = {"items_checked": int(P["item"].nunique()), "purchase_lines": int(len(P))}
    return ""


def prepare(f, x):
    sub = x["sub"]; rows = X.dec_rows(sub(f, "rows")); co = x["co"]
    cols = ["Basis", "Rate", "Quantity", "Period"] if sub(f, "subtype") == "increase" else ["Supplier", "Rate", "Quantity"]
    A = X.action(x, "price_review", "Price-review note (internal)", X.who(x, "purchase_head"), X.who(x, "finance_head"), cols, rows,
                 f"Price review: {f.item} - {f.party}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease confirm whether the new rate was negotiated and approved, ask the supplier for the cost break-up and benchmark "
                 f"with other sources. Record the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Rate approved", "Re-negotiate", "Change supplier"], "Note sent to the purchase head", 14,
                 "Needs a person to finish (purchase head decides)", "The decision is recorded, or later purchases come at the earlier / benchmark rate")
    return A, X.checks(f), "Purchase price above the earlier / benchmark rate"
