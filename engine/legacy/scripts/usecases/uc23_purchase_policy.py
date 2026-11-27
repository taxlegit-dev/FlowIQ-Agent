"""
UC23 - Purchase policy compliance (P2P-18 split / approval bypass + P2P-19 purchases without PO; catalogue P2P-11 and P2P-10).
Code is needed: every purchase bill is checked against the POs and the approval limit.

  (a) split bills: the same supplier, 2+ bills each below approval_limit_rs within split_window_days, together above it, and not
      covered by one PO above the limit. approval_limit_rs is the company's own limit (rules sheet); blank = Missing.
  (b) no PO: purchase bills without a PO link from a supplier for whom POs are normal (po_practice_pct of the company's purchase
      bills carry a PO) and above no_po_min_rs.
  (c) retrospective PO: a PO for the same supplier and item dated after a bill that had no PO link (within 30 days).
"""
import pandas as pd
from usecases import _lib as X

ID = "UC23"
WHY = "purchase approval policy"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID)
    lim = U.get("approval_limit_rs"); win = int(U.get("split_window_days", 7)); prac = float(U.get("po_practice_pct", 50)); nmin = float(U.get("no_po_min_rs", 50000))
    PV = X.vlive(D, "Purchase").copy()
    if PV.empty: return "0 findings: no purchase bills"
    I = X.items(D, "Purchase"); PO = X.vlive(D, "Purchase Order")
    po_link = set(I.loc[I["order_no"] != "", "voucher_key"])
    po_link |= set(PV.loc[PV["NARRATION"].fillna("").str.contains(r"\bPO\b|purchase order", case=False, regex=True) &
                          ~PV["NARRATION"].fillna("").str.contains(r"no PO|without PO|PO to follow", case=False, regex=True), "voucher_key"])
    PV["has_po"] = PV["voucher_key"].isin(po_link); PV["party"] = PV["PARTYLEDGERNAME"]
    # approval limits apply to the purchase value before GST: total less the tax lines (Duties & Taxes)
    L = X.lines(D, "Purchase"); tax = L[L["pg"] == "Duties & Taxes"].groupby("voucher_key")["a"].sum().abs()
    PV["tv"] = PV["amt"] - PV["voucher_key"].map(tax).fillna(0.0)
    share = 100.0 * PV["has_po"].mean()
    notes = []
    # (a) split bills under the approval limit
    if lim in (None, ""):
        notes.append("Missing: the company's purchase approval limit (rules sheet UC23 approval_limit_rs) - split bills not checked")
    else:
        lim = float(lim)
        for sup, g in PV[~PV["has_po"] & (PV["tv"] < lim)].sort_values("d").groupby("party"):
            g = g.to_dict("records"); used = set()
            for i, a in enumerate(g):
                if a["voucher_key"] in used: continue
                cl = [b for b in g[i:] if (b["d"] - a["d"]).days <= win and b["voucher_key"] not in used]
                tot = sum(b["tv"] for b in cl)
                if len(cl) >= 2 and tot > lim:
                    used |= {b["voucher_key"] for b in cl}
                    F.add(ID, f"{sup}: {len(cl)} bills of ₹{inr(min(b['tv'] for b in cl))}-{inr(max(b['tv'] for b in cl))} (before GST) within {(cl[-1]['d'] - cl[0]['d']).days} days, ₹{inr(tot)} together (approval limit ₹{inr(lim)})",
                          tot, 0.0, "UC23.split", "Purchases split to stay under the approval limit",
                          f"Each bill below the ₹{inr(lim)} limit (value before GST); together above it; no PO", "Real-Tally", "Approval-exception note to the finance head; check who approved",
                          f"UC23|split|{a['voucher_key']}", party=sup, vouchers=",".join(str(b["VOUCHERNUMBER"]) for b in cl), risk="control_violation",
                          extra="subtype=split;keys=" + "|".join(b["voucher_key"] for b in cl) + ";rows=" + X.enc_rows([[b["VOUCHERNUMBER"], str(b["d"].date()), b["REFERENCE"], inr(b["tv"])] for b in cl]))
    # (b) purchases without PO where POs are normal practice
    if share >= prac:
        for sup, g in PV[~PV["has_po"] & (PV["amt"] >= nmin)].groupby("party"):
            F.add(ID, f"{sup}: {len(g)} purchase bill(s) ₹{inr(g['amt'].sum())} without a purchase order", float(g["amt"].sum()), 0.0, "UC23.no_po",
                  "Purchase without a PO although POs are normal practice", f"{share:.0f}% of the company's purchase bills carry a PO; these do not",
                  "Real-Tally", "Approval-exception note; raise a PO before ordering", f"UC23|nopo|{sup}", party=sup,
                  vouchers=",".join(g["VOUCHERNUMBER"].astype(str)), risk="control_violation",
                  extra="subtype=nopo;keys=" + "|".join(g["voucher_key"]) + ";rows=" + X.enc_rows([[r.VOUCHERNUMBER, str(r.d.date()), r.REFERENCE, inr(r.amt)] for r in g.itertuples()]))
    # (c) retrospective PO
    POI = X.items(D, "Purchase Order")
    for r in PV[~PV["has_po"]].itertuples():
        il = I[I["voucher_key"] == r.voucher_key]
        for it in il.itertuples():
            m = POI[(POI["PARTYLEDGERNAME"] == r.party) & (POI["item"] == it.item) & (POI["d"] > r.d) & (POI["d"] <= r.d + pd.Timedelta(days=30))].copy()
            if m.empty: continue
            m["same_qty"] = (m["actual_qty"] - it.actual_qty).abs() < 0.001
            p = m.sort_values(["same_qty", "d"], ascending=[False, True]).iloc[0]
            F.add(ID, f"{r.party}: PO {p.VOUCHERNUMBER} dated {p.d.date()} raised {(p.d - r.d).days} days after bill {r.VOUCHERNUMBER} ({it.item})", float(r.amt), 0.0, "UC23.retro_po",
                  "PO raised after the purchase (regularisation)", f"Bill {r.VOUCHERNUMBER} {r.d.date()} had no PO; PO for {it.item} {p.actual_qty:,.0f} dated {p.d.date()}",
                  "Real-Tally", "Approval-exception note; enforce PO before order", f"UC23|retro|{r.voucher_key}", party=r.party, vouchers=f"{r.VOUCHERNUMBER},{p.VOUCHERNUMBER}",
                  risk="control_violation", extra=f"subtype=retro;keys={r.voucher_key}|{p.voucher_key};rows=" + X.enc_rows([[r.VOUCHERNUMBER, str(r.d.date()), "bill", inr(r.amt)], [p.VOUCHERNUMBER, str(p.d.date()), "PO", ""]]))
            break
    F.status[f"{ID}_kpi"] = {"bills": int(len(PV)), "with_po_pct": round(share, 1)}
    if notes: F.status[f"{ID}_review"] = " · ".join(notes)
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "approval_exception", "Approval-exception note (internal)", X.who(x, "finance_head"), X.who(x, "purchase_head"), ["Voucher", "Date", "Supplier ref", "Amount ₹"], rows,
                 f"Purchase policy exception: {f.party}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease confirm who approved these purchases and whether the approval matrix was followed.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Approved - documented", "Policy breach - action taken"], "Note sent to the finance head", 7,
                 "Needs a person to finish (finance head reviews)", "The decision is recorded")
    return A, X.checks(f), "Purchase approval policy not followed"
