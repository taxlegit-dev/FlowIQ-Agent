"""
UC48 - Amazon advertising spend control (marketplace operations; switched on per company, like UC9).

Code is needed: every advertising deduction is tied to its Amazon Ads invoice, every campaign's spend to its settings, and the
month's spend to the approved budget and ACoS target.
Data (scripts/amazon_ops.py): Amazon Ads invoices, Sponsored Products advertised product report (monthly), campaign report
(daily, this month), campaign settings, approved advertising budget (company record), Payments > Transactions (this month)
and - read only - the Apr-Oct payments report used by UC9 (earlier deductions).
  (a) deducted vs invoiced: "Cost of Advertising" deducted from the seller balance within days_to_deduct of an invoice, less any
      billing adjustment for that invoice, against the invoice total. The excess is a claim with Amazon Ads support.
  (b) spend after the end date: spend recorded for a campaign after the end date in its settings (it should have stopped);
      the spend plus GST is a claim for a credit.
  (c) over budget: the last complete month's spend above the approved budget - a decision for the finance head.
  (d) ads not paying back: a campaign whose last complete month ACoS (spend / attributed sales) is above acos_factor x the
      target ACoS, with spend of at least min_campaign_spend - pause or re-target. Not raised once the campaign is paused or
      ended in the settings (the saving = spend above the target ACoS for that month).
"""
import re
import pandas as pd
import amazon_ops as AO

ID = "UC48"
WHY = "Amazon advertising not as approved"


def detect(D, F, ctx):
    from common import inr
    T = ctx.thresholds(ID); tol = float(T.get("tol_rs", 1)); floor = float(T.get("min_finding_rs", 100))
    fac = float(T.get("acos_factor", 2)); mins = float(T.get("min_campaign_spend", 1000)); dd = int(T.get("days_to_deduct", 3))
    R = AO.load(ctx.cid, T, ["ads_invoices", "ads_product", "ads_daily", "campaigns", "ad_budget", "txn"])
    if R["ads_invoices"] is None and R["ads_product"] is None: return AO.missing(F, ID, R["_missing"])
    gst = 1 + float(T.get("ads_gst_pct", 18)) / 100
    # ---- (a) every invoice paid from the seller balance against the deductions
    ded = []
    U = AO.unified(ctx.cid)
    if U is not None:
        x = U[U["description"].astype(str).eq("Cost of Advertising")]
        ded += [(r.d, -float(r.total), "payments report") for r in x.itertuples()]
    tx = R["txn"]
    if tx is not None:
        tx = tx.copy(); tx["d"] = AO.txn_dates(tx); tx["a"] = tx["total"].map(AO.num).astype(float)
        x = tx[tx["description"].astype(str).eq("Cost of Advertising")]
        ded += [(r.d, -r.a, R["_file"]["txn"]) for r in x.itertuples()]
    n = 0
    if R["ads_invoices"] is not None:
        for r in R["ads_invoices"].to_dict("records"):
            if "deduct" not in str(r.get("Payment Method", "")).lower(): continue
            inv = r.get("Invoice Number", ""); idt = pd.Timestamp(r.get("Invoice Date")); tot = AO.num(r.get("Invoice Total"))
            hit = [x for x in ded if pd.notna(x[0]) and idt <= x[0] <= idt + pd.Timedelta(days=dd)]
            if not hit: continue                       # not deducted yet / outside the files: nothing to compare
            got = round(sum(x[1] for x in hit), 2)
            adj = round(tx[tx["description"].astype(str).str.contains(re.escape(inv)) & (tx["a"] > 0)]["a"].sum(), 2) if tx is not None else 0.0
            n += 1; excess = round(got - adj - tot, 2)
            if excess <= tol: continue
            F.add(ID, f"Advertising deducted above the invoice: {inv} ({r.get('Billing Period', '')})", excess, excess, "UC48.deducted_vs_invoice",
                  "Amazon deducted more from the seller balance than the Amazon Ads invoice for the period",
                  f"Invoice {inv} dated {idt.date()}: ₹{inr(tot)} (₹{inr(AO.num(r.get('Amount (excl GST)')))} + GST). Deducted: "
                  + "; ".join(f"{x[0].date()} ₹{inr(x[1])} ({x[2]})" for x in hit) + f"; billing adjustments ₹{inr(adj)}", "Amazon reports",
                  "Raise a case with Amazon Ads support for a credit of the excess deduction", f"UC48|invoice|{inv}",
                  severity="medium", risk="leakage", party="Amazon · Advertising", vouchers=inv, floor=floor,
                  extra=AO.enc({"kind": "claim", "support": "Ads support", "ref": inv, "period": r.get("Billing Period", ""), "invoice": tot, "deducted": got, "adjusted": adj}))
    # ---- (b) spend after the campaign's end date
    S = R["campaigns"]; ends = {}
    if S is not None:
        for r in S.to_dict("records"):
            ends[r["Campaign Name"]] = (r.get("End Date", ""), r.get("Status", ""), r.get("Advertised SKU", ""))
    if R["ads_daily"] is not None and ends:
        Dl = R["ads_daily"].copy(); Dl["sp"] = Dl["Spend (INR, excl GST)"].map(AO.num).astype(float)
        for c, g in Dl.groupby("Campaign Name"):
            end = ends.get(c, ("", "", ""))[0]
            if not end: continue
            late = g[g["Date"] > end]
            if late.empty: continue
            amt = round(late["sp"].sum() * gst, 2)
            cr = round(tx[tx["description"].astype(str).str.contains(re.escape(c)) & (tx["a"] > 0)]["a"].sum(), 2) if tx is not None else 0.0
            if amt - cr <= tol: continue
            F.add(ID, f"Ad spend after the campaign end date: {c}", amt - cr, amt - cr, "UC48.after_end_date",
                  f"The campaign was set to end on {end} but kept spending",
                  f"Settings: end date {end}, status {ends[c][1]}. Spend after the end date: " + "; ".join(f"{r.Date} ₹{inr(r.sp)}" for r in late.itertuples())
                  + f" = ₹{inr(late['sp'].sum())} + GST = ₹{inr(amt)}; credited so far ₹{inr(cr)}", "Amazon reports",
                  "Make sure the campaign is ended; ask Amazon Ads support to credit the spend after the end date on the next invoice", f"UC48|late|{c}",
                  severity="medium", risk="leakage", party="Amazon · Advertising", item=ends[c][2], vouchers=c, floor=floor,
                  extra=AO.enc({"kind": "claim", "support": "Ads support", "ref": c, "end": end, "days": len(late), "spend": round(late["sp"].sum(), 2), "with_gst": amt, "credited": cr}))
    # ---- (c) budget and (d) ACoS, last complete month
    P = R["ads_product"]
    if P is not None:
        P = P.copy(); P["sp"] = P["Spend (INR, excl GST)"].map(AO.num).astype(float); P["sales"] = P["7 Day Total Sales (INR)"].map(AO.num).astype(float)
        last = sorted(P["Month"].unique())[-1]; M = P[P["Month"] == last]; spend = round(float(M["sp"].sum()), 2)
        B = R["ad_budget"]; bud = tgt = None
        if B is not None:
            b = B[B["Month"] == last]
            if not b.empty: bud = AO.num(b.iloc[0]["Approved Budget (INR, excl GST)"]); tgt = AO.num(b.iloc[0]["Target ACoS"]) / 100
        if bud is not None and spend - bud > tol:
            F.add(ID, f"Advertising over the approved budget: {last}", round(spend - bud, 2), 0.0, "UC48.over_budget",
                  "Campaign budgets add up to more than the approved monthly advertising budget",
                  f"{last}: spend ₹{inr(spend)} (excl GST) across {M['Campaign Name'].nunique()} campaigns vs approved ₹{inr(bud)} ({B.iloc[0].get('Approved By', '')})",
                  "Amazon reports + approved budget", "Approve the overrun or cut the campaign daily budgets to fit the approved budget", f"UC48|budget|{last}",
                  severity="medium", risk="margin", party="Amazon · Advertising", vouchers=last, floor=floor,
                  extra=AO.enc({"kind": "budget", "month": last, "spend": spend, "budget": bud,
                                "rows": [[c, round(g["sp"].sum(), 2), round(g["sales"].sum(), 2)] for c, g in M.groupby("Campaign Name")]}))
        if tgt:
            for c, g in M.groupby("Campaign Name"):
                sp, sa = g["sp"].sum(), g["sales"].sum(); acos = sp / sa if sa else 9.99
                st = ends.get(c, ("", "", ""))[1]
                if sp < mins or acos <= tgt * fac: continue
                if re.search(r"paused|ended|archived", st, re.I): continue
                save = round(sp - sa * tgt, 2)
                F.add(ID, f"Campaign not paying back: {c} (ACoS {acos * 100:.0f}%)", round(sp, 2), save, "UC48.acos",
                      f"ACoS {acos * 100:.0f}% against a target of {tgt * 100:.0f}% - the campaign costs more than the sales it brings",
                      f"{last}: spend ₹{inr(sp)}, attributed sales ₹{inr(sa)}, ACoS {acos * 100:.1f}% (target {tgt * 100:.0f}%, flagged above {tgt * fac * 100:.0f}%); status {st or 'not in the settings'}",
                      "Amazon reports + approved budget", "Pause the campaign or cut its bids / re-target it", f"UC48|acos|{c}",
                      severity="low", risk="margin", party="Amazon · Advertising", item=str(g["Advertised SKU"].iloc[0]), vouchers=c, floor=floor,
                      extra=AO.enc({"kind": "acos", "month": last, "campaign": c, "spend": round(sp, 2), "sales": round(sa, 2), "acos": round(acos * 100, 1), "target": tgt * 100}))
        F.status[f"{ID}_kpi"] = {"month": last, "spend_excl_gst": spend, "budget": bud, "invoices_checked": n, "campaigns": int(M["Campaign Name"].nunique())}
    if R["_missing"]: AO.missing(F, ID, R["_missing"])
    return ""


def prepare(f, x):
    from usecases import _lib as X
    d = AO.dec(f); inr = x["inr"]; co = x["co"]; k = d.get("kind")
    if k == "claim":
        if "invoice" in d:
            rows = [[d["ref"], d.get("period", ""), inr(d["invoice"]), inr(d["deducted"]), inr(d.get("adjusted", 0)), inr(float(f.amount_at_stake or 0))]]
            cols = ["Invoice", "Billing period", "Invoice total ₹", "Deducted ₹", "Adjusted ₹", "To claim ₹"]
        else:
            rows = [[d["ref"], d.get("end", ""), str(d.get("days", "")), inr(d.get("spend", 0)), inr(d.get("with_gst", 0)), inr(d.get("credited", 0))]]
            cols = ["Campaign", "End date", "Days after end", "Spend ₹ (excl GST)", "With GST ₹", "Credited ₹"]
        return AO.claim_action(x, f, d, "Amazon claim (Seller Support case)", f.recommended_action, cols, rows), X.checks(f), f.root_cause_hypothesis
    if k == "budget":
        rows = [[c, inr(s), inr(a)] for c, s, a in d.get("rows", [])]
        A = X.action(x, "ads_review", "Advertising decision", X.who(x, "finance_head"), X.who(x, "sales_head"), ["Campaign", "Spend ₹", "Attributed sales ₹"], rows,
                     f"Decision needed - {f.title}",
                     f"Hi,\n\n{f.title}: spend ₹{inr(d['spend'])} against the approved ₹{inr(d['budget'])}.\n{{TABLE}}\n\nPlease decide: approve the overrun, or cut the "
                     f"campaign daily budgets so next month stays within the approved budget.\n\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                     ["Overrun approved", "Budgets cut to the approved limit"], "Decision requested from the finance head", 2,
                     "Closes when the decision is recorded", "The decision is recorded")
        return A, X.checks(f), f.root_cause_hypothesis
    rows = [[d.get("campaign", ""), d.get("month", ""), inr(d.get("spend", 0)), inr(d.get("sales", 0)), f"{d.get('acos', 0)}%", f"{d.get('target', 0):.0f}%"]]
    A = X.action(x, "ads_review", "Advertising decision", X.who(x, "finance_head"), X.who(x, "sales_head"),
                 ["Campaign", "Month", "Spend ₹", "Attributed sales ₹", "ACoS", "Target ACoS"], rows, f"Decision needed - {f.title}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease pause the campaign or cut its bids / re-target it in Campaign Manager. Saving at the target ACoS: ₹{inr(float(f.expected_impact or 0))} a month.\n\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Campaign paused", "Bids cut / re-targeted", "Keep running"], "Decision requested from the finance head", 2,
                 "Closes by itself when the campaign shows as paused or ended in the next download, or when the decision is recorded",
                 "The campaign is paused / ended in Campaign Manager, or the decision is recorded")
    return A, X.checks(f), f.root_cause_hypothesis
