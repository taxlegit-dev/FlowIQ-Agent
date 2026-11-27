"""
UC52 - Month-end provision for expected Amazon returns (marketplace operations; switched on per company, like UC9).

Code is needed: the provision is worked out SKU by SKU from the company's own return history and checked against Tally.
Data (all read only): the Seller Central payments report (orders and refunds, the file UC9 uses), the SKU master (landed cost),
the FBA customer returns report and the own-warehouse returns receiving log (share of returns that come back resaleable), and
the stored Tally data (the provision ledger).
For the last complete month in the payments report (the period end):
    return rate      = units refunded / units shipped, on the orders of the earlier months (their return window is over)
    still to return  = the month's units shipped x return rate - units of those orders already refunded by the period end
    refund liability = still to return x the month's average net selling price (excl GST)
    goods back       = still to return x resaleable share x landed cost
    provision        = refund liability - goods back
The provision is due in Tally at the period end (a ledger matching provision_ledger_regex). Missing or short by more than
tol_pct -> a journal to pass (accounts team); closes by itself when the journal is in Tally at the next sync.
"""
import glob, os, re
import pandas as pd
import amazon_ops as AO

ID = "UC52"
WHY = "Amazon returns provision not in the books"


def detect(D, F, ctx):
    from common import inr
    T = ctx.thresholds(ID); floor = float(T.get("min_finding_rs", 100)); tol = float(T.get("tol_pct", 5)) / 100
    rx = T.get("provision_ledger_regex") or r"provision.*return|refund liabilit|expected return"
    U = AO.unified(ctx.cid); M = AO.sku_master(ctx.cid)
    if U is None or M is None:
        return AO.missing(F, ID, (["Seller Central payments report (unified transactions)"] if U is None else []) + (["SKU master with landed cost"] if M is None else []))
    O = U[U["type"] == "Order"].copy(); Rf = U[U["type"] == "Refund"].copy()
    O["m"] = O["d"].dt.to_period("M")
    pe_m = O["m"].max(); pe = pe_m.to_timestamp(how="end").normalize()
    if pd.Timestamp(D["asof"]) < pe: pe_m = pe_m - 1; pe = pe_m.to_timestamp(how="end").normalize()
    # resaleable share of returns that came back (FBA customer returns + own warehouse log)
    base = AO.recon_folder(ctx.cid); back = good = 0.0
    for f in [x for x in AO.find_all(ctx.cid, r"fba.?customer.?returns?|customer.?returns?.?report") if x.lower().endswith(".txt")]:
        r = pd.read_csv(f, sep="\t", dtype=str); q = r["quantity"].map(AO.num).astype(float)
        back += q.sum(); good += q[r["detailed-disposition"].astype(str).str.upper().eq("SELLABLE")].sum()
    for f in [x for x in AO.find_all(ctx.cid, r"returns?.?receiving.?log|returns?.?received") if x.lower().endswith(".csv")]:
        r = pd.read_csv(f, dtype=str); r = r[~r["Condition on receipt"].astype(str).str.contains("removal", case=False)]; q = r["Units"].map(AO.num).astype(float)
        back += q.sum(); good += q[r["Condition on receipt"].astype(str).str.contains("resaleable", case=False) & ~r["Condition on receipt"].astype(str).str.contains("not resaleable", case=False)].sum()
    share = good / back if back else 0.0
    refunded = Rf.groupby(["order id", "Sku"])["quantity"].sum()
    rows, liab, goods = [], 0.0, 0.0
    for sku, g in O.groupby("Sku"):
        if sku not in M.index: continue
        hist = g[g["m"] < pe_m]; cur = g[g["m"] == pe_m]
        if cur.empty or hist.empty: continue
        hs = hist["quantity"].sum(); hr = sum(refunded.get((o, sku), 0) for o in hist["order id"].unique())
        rate = hr / hs if hs else 0.0
        cs = cur["quantity"].sum()
        done = Rf[(Rf["Sku"] == sku) & Rf["order id"].isin(set(cur["order id"])) & (Rf["d"] <= pe)]["quantity"].sum()
        todo = max(0.0, cs * rate - done)
        if todo <= 0: continue
        price = float((cur["product sales"].sum() + cur["promotional rebates"].sum()) / cs)
        lc = AO.num(M.loc[sku, "Landed cost"])
        l, gb = todo * price, todo * share * lc
        liab += l; goods += gb
        rows.append([sku, int(cs), f"{rate * 100:.1f}%", int(done), round(todo, 1), round(price, 2), round(l, 2), round(gb, 2), round(l - gb, 2)])
    need = round(float(liab - goods), 2); share = float(share)
    L = D["L_live"]; led = sorted({x for x in D["lp"] if re.search(rx, x, re.I)})
    have = round(float(L[L["ledger"].isin(led) & (L["d"] <= pe)]["a"].sum()), 2) if led else 0.0     # credit balance (Tally: + = credit)
    F.status[f"{ID}_kpi"] = {"period_end": str(pe.date()), "provision_required": need, "in_tally": have, "resaleable_share_pct": round(share * 100, 1), "skus": len(rows)}
    if need <= 0 or have >= need * (1 - tol): return ""
    short = round(need - max(0.0, have), 2)
    F.add(ID, f"Provision for expected Amazon returns not booked at {pe.date()}", short, 0.0, "UC52.provision",
          "Sales are booked when shipped, but some of the month's orders will still be returned and refunded",
          f"Period end {pe.date()}: refund liability ₹{inr(liab)} on {sum(r[4] for r in rows):.0f} units still expected back across {len(rows)} SKUs (return rates from the earlier months' orders), "
          f"less goods expected back ₹{inr(goods)} ({share * 100:.0f}% come back resaleable, at landed cost) = provision ₹{inr(need)}. In Tally: "
          + (f"₹{inr(have)} in {', '.join(led)}" if led else "no provision ledger") + ".", "Real-Tally + Amazon reports",
          f"Pass a journal dated {pe.date()}: Dr Amazon Sales Returns, Cr Provision for Expected Sales Returns ₹{inr(short)}; reverse it next month when the returns are booked",
          f"UC52|provision|{pe.date()}", severity="medium", risk="compliance", party="Amazon · Month-end close", vouchers=str(pe.date()), floor=floor,
          extra=AO.enc({"kind": "provision", "period_end": str(pe.date()), "need": need, "have": have, "short": short, "liability": round(liab, 2), "goods": round(goods, 2),
                        "share": round(share * 100, 1), "rows": sorted(rows, key=lambda r: -r[8])[:12]}))
    return ""


def prepare(f, x):
    from usecases import _lib as X
    d = AO.dec(f); inr = x["inr"]; co = x["co"]
    rows = [[r[0], str(r[1]), r[2], str(r[3]), f"{r[4]:.1f}", inr(r[6]), inr(r[7]), inr(r[8])] for r in d.get("rows", [])]
    A = X.action(x, "accrual_journal", "Month-end journal", X.who(x, "accountant"), X.who(x, "finance_head"),
                 ["SKU", "Units shipped", "Return rate", "Already refunded", "Still to return", "Refund liability ₹", "Goods back ₹", "Provision ₹"], rows,
                 f"Month-end journal - provision for expected Amazon returns at {d.get('period_end', '')}",
                 f"Hi,\n\nThe provision for returns still expected on the month's Amazon sales is not in Tally:\n{{TABLE}}\n\n"
                 f"Refund liability ₹{inr(d.get('liability', 0))} less goods expected back ₹{inr(d.get('goods', 0))} = ₹{inr(d.get('need', 0))} (in Tally now: ₹{inr(d.get('have', 0))}).\n"
                 f"Please pass a journal dated {d.get('period_end', '')}: Dr Amazon Sales Returns / Cr Provision for Expected Sales Returns ₹{inr(d.get('short', 0))}, "
                 f"and reverse it at the start of next month.\n\nRecord when done: {{RESPOND}}\n\nFinance, {co}",
                 ["Journal passed in Tally", "Not needed - explained"], "Journal task sent to the accountant", 3,
                 "Closes by itself when the provision is in Tally at the next sync", "The provision journal is in Tally at the period end")
    return A, X.checks(f), f.root_cause_hypothesis
