"""
UC50 - Amazon net margin by SKU after fees, returns and advertising (marketplace operations; switched on per company, like UC9).

Code is needed: every order, refund and fee line of the period is grouped by SKU and set against the landed cost and the SKU's
advertising spend.
Data: the Seller Central payments report (unified transactions, read only - the file UC9 uses), the SKU master with landed cost
(read only), and the Sponsored Products advertised product report (scripts/amazon_ops.py) for the same months.
For each SKU over the last `months` complete months in both files:
    net sales      = product sales + shipping credits + promotional rebates, net of refunds (all excl GST, as Amazon reports them)
    Amazon fees    = selling fees + FBA fees + other transaction fees, excl the GST on them (claimed as input credit; gst_on_fees_pct)
    cost of goods  = (units shipped - units refunded) x landed cost (SKU master)
    advertising    = spend on the SKU's ads (excl GST)
    net margin     = net sales - fees - cost of goods - advertising
A SKU whose net margin is below min_margin_pct of its net sales is raised for a pricing / advertising decision. Storage and
other account-level fees are not allocated (they are small and not per SKU) - stated in the evidence.
"""
import pandas as pd
import amazon_ops as AO

ID = "UC50"
WHY = "SKU losing money on Amazon"


def detect(D, F, ctx):
    from common import inr
    T = ctx.thresholds(ID); minm = float(T.get("min_margin_pct", 5)) / 100; floor = float(T.get("min_finding_rs", 100))
    months = int(T.get("months", 3)); gf = 1 + float(T.get("gst_on_fees_pct", 18)) / 100
    R = AO.load(ctx.cid, T, ["ads_product"]); U = AO.unified(ctx.cid); M = AO.sku_master(ctx.cid)
    miss = list(R["_missing"]) + (["Seller Central payments report (unified transactions)"] if U is None else []) + (["SKU master with landed cost"] if M is None else [])
    if U is None or M is None: return AO.missing(F, ID, miss)
    U = U[U["type"].isin(["Order", "Refund"])].copy(); U["m"] = U["d"].dt.strftime("%Y-%m")
    P = R["ads_product"]
    have = sorted(U["m"].dropna().unique())
    if P is not None:
        P = P.copy(); P["sp"] = P["Spend (INR, excl GST)"].map(AO.num).astype(float)
        have = [m for m in have if m in set(P["Month"])]
    per = have[-months:]
    if not per: return AO.missing(F, ID, miss + ["months present in both the payments report and the advertising report"])
    U = U[U["m"].isin(per)]
    ads = P[P["Month"].isin(per)].groupby("Advertised SKU")["sp"].sum().to_dict() if P is not None else {}
    rows = []
    for sku, g in U.groupby("Sku"):
        if sku not in M.index: continue
        o, r = g[g["type"] == "Order"], g[g["type"] == "Refund"]
        sales = float(g["product sales"].sum() + g["shipping credits"].sum() + g["promotional rebates"].sum())
        fees = -float(g["selling fees"].sum() + g["fba fees"].sum() + g["other transaction fees"].sum()) / gf
        units = float(o["quantity"].sum() - r["quantity"].sum()); lc = AO.num(M.loc[sku, "Landed cost"]); cogs = units * lc
        ad = float(ads.get(sku, 0)); net = sales - fees - cogs - ad
        rows.append({"sku": sku, "item": M.loc[sku, "Item (Tally stock item)"], "units": units, "sales": round(sales, 2), "fees": round(fees, 2), "cogs": round(cogs, 2),
                     "ads": round(ad, 2), "net": round(net, 2), "pct": round(100 * net / sales, 1) if sales else 0.0, "pre_ads_pct": round(100 * (net + ad) / sales, 1) if sales else 0.0,
                     "refunds": float(r["quantity"].sum()), "shipped": float(o["quantity"].sum()), "price": AO.num(M.loc[sku, "Selling price incl GST"]), "lc": lc})
    S = pd.DataFrame(rows)
    span = f"{per[0]} to {per[-1]}"
    for x in S.itertuples():
        if x.sales <= 0 or x.net >= minm * x.sales: continue
        gap = round(minm * x.sales - x.net, 2)
        why = ("Loses money after advertising" if x.net < 0 else f"Margin {x.pct}% after advertising, below the {minm * 100:.0f}% minimum") + \
              (f" - advertising is {100 * x.ads / x.sales:.0f}% of its sales" if x.ads else "")
        F.add(ID, f"{x.item} ({x.sku}): net margin {x.pct}% after fees, returns and ads", gap, gap, "UC50.low_margin", why,
              f"{span}: {x.shipped:.0f} units shipped, {x.refunds:.0f} refunded; net sales ₹{inr(x.sales)}; Amazon fees ₹{inr(x.fees)} (excl GST); cost of goods ₹{inr(x.cogs)} "
              f"({x.units:.0f} x ₹{x.lc:,.0f} landed); advertising ₹{inr(x.ads)}; net margin ₹{inr(x.net)} ({x.pct}%; {x.pre_ads_pct}% before ads). "
              f"Storage and account-level fees not allocated.", "Amazon reports + SKU master",
              "Decide: raise the price, cut the SKU's advertising, or stop selling it on this channel", f"UC50|sku|{x.sku}|{span}",
              severity="medium" if x.net < 0 else "low", risk="margin", party="Amazon · SKU margin", item=x.sku, vouchers=x.sku, floor=floor,
              extra=AO.enc({"kind": "margin", "span": span, "sku": x.sku, "item": x.item, "sales": x.sales, "fees": x.fees, "cogs": x.cogs, "ads": x.ads, "net": x.net,
                            "pct": x.pct, "pre": x.pre_ads_pct, "price": x.price, "target": minm * 100}))
    F.status[f"{ID}_kpi"] = {"period": span, "skus": int(len(S)), "net_sales": round(float(S["sales"].sum()), 2) if len(S) else 0,
                             "net_margin": round(float(S["net"].sum()), 2) if len(S) else 0, "below_minimum": int((S["net"] < minm * S["sales"]).sum()) if len(S) else 0}
    if miss: AO.missing(F, ID, miss)
    return ""


def prepare(f, x):
    from usecases import _lib as X
    d = AO.dec(f); inr = x["inr"]; co = x["co"]
    rows = [[d.get("item", ""), d.get("span", ""), inr(d.get("sales", 0)), inr(d.get("fees", 0)), inr(d.get("cogs", 0)), inr(d.get("ads", 0)), inr(d.get("net", 0)), f"{d.get('pct', 0)}%"]]
    A = X.action(x, "sku_margin_review", "SKU margin decision", X.who(x, "finance_head"), X.who(x, "sales_head"),
                 ["SKU", "Period", "Net sales ₹", "Amazon fees ₹", "Cost of goods ₹", "Advertising ₹", "Net margin ₹", "Margin"], rows,
                 f"Decision needed - {f.title}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nThe minimum net margin is {d.get('target', 5):.0f}%. Please decide: raise the selling price (now ₹{d.get('price', 0):,.0f}), cut the "
                 f"SKU's advertising, or stop selling it on Amazon.\n\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Price raised", "Advertising cut", "Stop selling on Amazon", "Keep as is"], "Decision requested from the finance head", 2,
                 "Closes when the decision is recorded", "The decision is recorded")
    return A, X.checks(f), f.root_cause_hypothesis
