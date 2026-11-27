"""
UC54 - FBA restock at the reorder level, and the FBA storage fee check (marketplace operations; switched on per company).

Code is needed: each SKU's days of stock at Amazon is worked out from the restock report and set against the replenishment lead
time and the stock in the company's own warehouse in Tally; the storage fee is priced from the rate card.
Data: FBA restock inventory report, monthly storage fees report, Payments > Transactions (scripts/amazon_ops.py); the stored
Tally data (stock by godown); the seller fee schedule and SKU master (read only, the files UC9 uses).
  (a) reorder level: (available + inbound) / units sold a day below lead_time_days + safety_days. If the own warehouse (Tally
      godown own_godown) holds stock, send an FBA shipment; if not, the item has to be bought. Sales at risk = units a day x
      the days short of the reorder level x selling price. Closes by itself when the next report shows enough stock / inbound.
  (b) storage fee: the fee charged for the month (transactions) against average units x the rate card rate + GST (the storage
      fee report). An excess is a claim.
"""
import glob, os, re
import pandas as pd
import amazon_ops as AO

ID = "UC54"
WHY = "Amazon stock below the reorder level"


def _rate_card_storage(cid):
    fs = [f for f in AO.find_all(cid, r"fee.?schedule|rate.?card|selling.?fees?") if f.lower().endswith(".csv")]
    if not fs: return None
    R = pd.read_csv(fs[-1], dtype=str).fillna("")
    r = R[R.iloc[:, 0].str.contains("storage", case=False)]
    if r.empty: return None
    txt = r.iloc[0, 3]; nums = [float(x) for x in re.findall(r"Rs\s*([\d.]+)", txt)]
    gst = AO.num(r.iloc[0, 4]) / 100
    return {"base": nums[0] if nums else None, "peak": nums[1] if len(nums) > 1 else None, "peak_months": (9, 10) if "Sep-Oct" in txt else (), "gst": gst, "text": txt}


def detect(D, F, ctx):
    from common import inr
    from usecases import _lib as X
    T = ctx.thresholds(ID); floor = float(T.get("min_finding_rs", 100)); lead = float(T.get("lead_time_days", 7)); safety = float(T.get("safety_days", 7))
    own = AO.tally_names(D, T, ctx.cid)["own_godown"]; cover = float(T.get("ship_cover_days", 30)); tol = float(T.get("tol_rs", 2))
    R = AO.load(ctx.cid, T, ["restock", "storage", "txn"]); M = AO.sku_master(ctx.cid)
    if R["restock"] is None and R["storage"] is None: return AO.missing(F, ID, R["_missing"])
    if not own: F.status[f"{ID}_names"] = "Missing: the company's own warehouse godown was not found in Tally - set own_godown in the rules; restock advice treats the warehouse as empty"
    gs = X.godown_stock(D, cid=ctx.cid)
    n_low = 0
    if R["restock"] is not None:
        asof = AO.report_date(R["_file"]["restock"])
        for r in R["restock"].to_dict("records"):
            sku = r["Merchant SKU"]; a = AO.num(r["Available"]); inb = AO.num(r["Inbound"]); s30 = AO.num(r["Units Sold Last 30 Days"])
            if s30 <= 0: continue
            rate = s30 / 30; days = (a + inb) / rate; rop = lead + safety
            if days >= rop: continue
            n_low += 1
            item = M.loc[sku, "Item (Tally stock item)"] if M is not None and sku in M.index else r.get("Product Name", sku)
            price = AO.num(M.loc[sku, "Selling price incl GST"]) if M is not None and sku in M.index else 0.0
            wh = float(gs.get((item, own), 0)) if gs else 0.0
            short_days = max(0.0, lead - days)                       # days with no stock before a shipment sent today arrives
            risk = round(rate * max(short_days, 1.0) * price, 2)
            send = int(max(0, round(rate * (cover + lead) - a - inb)))
            act = (f"Send an FBA shipment of {min(send, int(wh))} units from {own} (holds {wh:.0f})" if wh > 0 else f"Buy: {own} holds no stock - place a purchase order with the supplier")
            F.add(ID, f"{item} ({sku}): {days:.1f} days of stock at Amazon - below the {rop:.0f}-day reorder level", risk, 0.0, "UC54.reorder",
                  "Amazon stock will run out before a new shipment can reach the fulfilment centre" if days < lead else "Amazon stock is below the reorder level",
                  f"Restock report {asof.date() if asof is not None else ''}: available {a:.0f}, inbound {inb:.0f}, {s30:.0f} sold in the last 30 days ({rate:.1f} a day) = {days:.1f} days; "
                  f"reorder level {lead:.0f} days lead time + {safety:.0f} days safety; Amazon alert: {r.get('Alert', '') or 'none'}. Tally: {wh:.0f} units in {own}. "
                  f"Sales at risk ₹{inr(risk)} ({max(short_days, 1.0):.1f} days x {rate:.1f} units x ₹{price:,.0f}).", "Amazon reports + Real-Tally", act,
                  f"UC54|reorder|{sku}", severity="medium" if days < lead else "low", risk="working_capital", party="Amazon · FBA stock", item=sku, vouchers=sku, floor=floor,
                  extra=AO.enc({"kind": "reorder", "sku": sku, "item": item, "available": a, "inbound": inb, "sold30": s30, "days": round(days, 1), "rop": rop,
                                "warehouse": wh, "send": min(send, int(wh)) if wh > 0 else send, "own": own, "buy": wh <= 0}))
    # ---- (b) storage fee
    rc = _rate_card_storage(ctx.cid); st_note = ""
    if R["storage"] is not None and rc and rc["base"] is not None:
        S = R["storage"].copy(); mon = str(S["Month"].iloc[0]); mm = int(mon[-2:])
        rate = rc["peak"] if (rc["peak"] and mm in rc["peak_months"]) else rc["base"]
        due = round(S["Average Units"].map(AO.num).astype(float).sum() * rate * (1 + rc["gst"]), 2)
        ch = 0.0
        if R["txn"] is not None:
            t = R["txn"]; x = t[t["description"].astype(str).str.fullmatch(r"Storage Fee", case=False)]
            ch = round(-x["total"].map(AO.num).astype(float).sum(), 2)
        st_note = f"{mon}: charged ₹{inr(ch)}, due ₹{inr(due)} ({S['Average Units'].map(AO.num).astype(float).sum():,.1f} average units x ₹{rate} + GST)"
        if ch - due > tol:
            F.add(ID, f"FBA storage fee above the rate card: {mon}", round(ch - due, 2), round(ch - due, 2), "UC54.storage_fee",
                  "Storage fee charged above average units x the rate card rate", st_note + f"; rate card: {rc['text']}", "Amazon reports + rate card",
                  "Raise a case with Amazon Seller Support for the excess storage fee", f"UC54|storage|{mon}", severity="low", risk="leakage",
                  party="Amazon · FBA stock", vouchers=mon, floor=floor, extra=AO.enc({"kind": "claim", "ref": mon, "what": "Storage fee", "charged": ch, "refunded": 0, "due": due}))
    F.status[f"{ID}_kpi"] = {"skus_below_reorder_level": n_low, "storage_fee_check": st_note or "not checked"}
    if R["_missing"]: AO.missing(F, ID, R["_missing"])
    return ""


def prepare(f, x):
    from usecases import _lib as X
    d = AO.dec(f); inr = x["inr"]; co = x["co"]
    if d.get("kind") == "claim":
        rows = [[d.get("ref", ""), d.get("what", ""), "", inr(d.get("charged", 0)), "0", inr(d.get("due", 0)), inr(float(f.amount_at_stake or 0))]]
        return AO.claim_action(x, f, d, "Amazon claim (Seller Support case)", f.recommended_action,
                               ["Month", "Fee", "", "Charged ₹", "Refunded ₹", "Due ₹", "To claim ₹"], rows), X.checks(f), f.root_cause_hypothesis
    rows = [[d.get("item", ""), d.get("sku", ""), f"{d.get('available', 0):.0f}", f"{d.get('inbound', 0):.0f}", f"{d.get('sold30', 0):.0f}", f"{d.get('days', 0)}", f"{d.get('warehouse', 0):.0f}", str(d.get("send", 0))]]
    what = (f"place a purchase order with the supplier ({d.get('own', '')} holds no stock)" if d.get("buy") else
            f"create an FBA inbound shipment of {d.get('send', 0)} units from {d.get('own', '')} to the fulfilment centre")
    A = X.action(x, "reorder_proposal", "Restock decision", X.who(x, "finance_head"), X.who(x, "warehouse"),
                 ["Item", "SKU", "Available at Amazon", "Inbound", "Sold last 30 days", "Days of stock", "In own warehouse", "Units to send"], rows,
                 f"Restock needed - {f.title}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease approve: {what}. Sales at risk if it runs out: ₹{inr(float(f.amount_at_stake or 0))}.\n\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Shipment approved", "Purchase order approved", "Not now"],
                 "Restock decision requested", 1, "Closes by itself when the next restock report shows enough stock or the shipment inbound",
                 "The next restock report shows the SKU above the reorder level (stock or inbound), or the decision is recorded")
    return A, X.checks(f), f.root_cause_hypothesis
