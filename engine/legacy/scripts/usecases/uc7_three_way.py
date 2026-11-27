"""
UC7 - Purchase Order / Goods Receipt (Receipt Note) / supplier bill three-way match, item by item.

Data (all from Tally, item lines): Purchase Orders, Receipt Notes (GRN) and purchase bills. A bill line is linked to its
PO by the Order No. and to its GRN by the Tracking No. Tally keeps on the line; without those links the PO / GRN of the
same supplier and item (latest before the bill / within the GRN window) is used and the finding says so.
Checks run only when their data exists (config/usecase_requirements.yaml); otherwise they are reported as Missing.
A receipt note is used up as bills are matched to it (oldest bill first), so one GRN cannot cover two bills.
Findings (one per bill): billed quantity above the received quantity, billed rate above the PO rate, and goods billed
with no receipt note while the company does record receipt notes.
"""
import pandas as pd

ID = "UC7"
WHY = "possible overbilling"


def _lines(D, base):
    from run_usecases import fnum
    v = D["live"]; v = v[v["BASETYPE"] == base][["voucher_key", "VOUCHERNUMBER", "PARTYLEDGERNAME", "txn_date"]]
    I = D["inventory_lines"]
    if I.empty or v.empty: return pd.DataFrame()
    x = I.drop(columns=[c for c in v.columns if c != "voucher_key" and c in I.columns]).merge(v, on="voucher_key")   # item lines already carry date / party
    for c in ("billed_qty", "actual_qty", "rate", "amount"): x[c] = x[c].map(fnum) if c in x else 0.0
    for c in ("order_no", "tracking_no"):
        if c not in x: x[c] = ""
        x[c] = x[c].fillna("").astype(str).str.strip().replace({"Not Applicable": "", "nan": ""})
    return x


def detect(D, F, ctx):
    from common import inr
    from run_usecases import fnum
    U = ctx.thresholds(ID); rtol = float(U.get("rate_tolerance_pct", 1)) / 100; qtol = float(U.get("qty_tolerance", 0)); win = int(U.get("grn_window_days", 30))
    cov_min = float(U.get("grn_coverage_pct", 80) or 0)
    bills = _lines(D, "Purchase")
    if bills.empty: return "Missing: no item lines on purchase bills (bills are entered in accounting mode)"
    po, grn = _lines(D, "Purchase Order"), _lines(D, "Receipt Note")
    can_rate, _ = ctx.check(ID, "rate_billed_vs_po"); can_qty, _ = ctx.check(ID, "qty_billed_vs_received"); can_nogrn, _ = ctx.check(ID, "bill_without_grn")
    if po.empty and grn.empty: return "Missing: no Purchase Orders or Receipt Notes in Tally - nothing to match the bills against"
    if not (can_rate or can_qty or can_nogrn): return "Missing: see the data inventory for what this check needs"
    # debit notes already booked against a bill (same supplier; reference = the bill no. / supplier invoice, or allocated to the bill)
    v = D["live"]; dn = v[v["BASETYPE"] == "Debit Note"]
    B = D["bill_allocations"]; dnb = B[B["voucher_key"].isin(set(dn["voucher_key"]))]
    dn_amt = {}
    for r in dn.itertuples():
        for key in {str(r.REFERENCE or "").strip()} | set(dnb.loc[dnb["voucher_key"] == r.voucher_key, "bill_name"].astype(str)):
            if key: dn_amt[(r.PARTYLEDGERNAME, key)] = dn_amt.get((r.PARTYLEDGERNAME, key), 0.0) + abs(fnum(r.total_debit))
    bref = v.set_index("voucher_key")["REFERENCE"].fillna("").astype(str)
    grn_items = set(grn["item"]) if not grn.empty else set()
    hits, used, po_used, cover = {}, {}, {}, {}
    bills = bills.sort_values(["txn_date", "VOUCHERNUMBER"])
    for b in bills.itertuples():
        out = []
        if can_rate and not po.empty:
            c = po[(po["item"] == b.item) & (po["VOUCHERNUMBER"] == b.order_no)] if b.order_no else pd.DataFrame()
            how, probable = "Order No. on the bill", False
            if c.empty:
                c = po[(po["item"] == b.item) & (po["PARTYLEDGERNAME"] == b.PARTYLEDGERNAME) & (po["txn_date"] <= b.txn_date)].sort_values("txn_date").tail(1)
                how, probable = "probable: latest PO for this supplier and item", True
            if not c.empty and c["rate"].iloc[0] > 0 and b.rate > c["rate"].iloc[0] * (1 + rtol):
                pr = c["rate"].iloc[0]; amt = (b.rate - pr) * b.billed_qty
                out.append(("rate" + ("_probable" if probable else ""), amt, f"{b.item}: billed rate {inr(b.rate)} vs PO {c['VOUCHERNUMBER'].iloc[0]} rate {inr(pr)} ({how})", f"{b.item}~PO {c['VOUCHERNUMBER'].iloc[0]}~{pr:.2f}~{b.rate:.2f}~{b.billed_qty:g}~{amt:.2f}"))
            # billed quantity above the ordered quantity, cumulative over all bills against that order (linked orders only)
            if not probable and not c.empty:
                k = (c["voucher_key"].iloc[0], b.item); oq = float(c["billed_qty"].iloc[0] or c["actual_qty"].iloc[0] or 0)
                po_used[k] = po_used.get(k, 0.0) + b.billed_qty
                if oq > 0 and po_used[k] > oq + qtol:
                    over_q = min(b.billed_qty, po_used[k] - oq); amt = over_q * b.rate
                    out.append(("over_po", amt, f"{b.item}: billed {po_used[k]:g} in total vs {oq:g} ordered on PO {c['VOUCHERNUMBER'].iloc[0]}", f"{b.item}~PO {c['VOUCHERNUMBER'].iloc[0]} qty~{oq:g}~{b.rate:.2f}~{po_used[k]:g}~{amt:.2f}"))
        if (can_qty or can_nogrn) and not grn.empty:
            c = grn[(grn["item"] == b.item) & (grn["VOUCHERNUMBER"] == b.tracking_no)] if b.tracking_no else pd.DataFrame()
            linked = not c.empty; how = "Tracking No. on the bill"
            if c.empty:
                d = pd.to_datetime(b.txn_date); g = grn[(grn["item"] == b.item) & (grn["PARTYLEDGERNAME"] == b.PARTYLEDGERNAME)]
                c = g[(pd.to_datetime(g["txn_date"]) - d).abs().dt.days <= win]; how = f"probable: receipt notes for this supplier and item within {win} days"
            cv = cover.setdefault(b.PARTYLEDGERNAME, [0, 0]); cv[1] += 1; cv[0] += 0 if c.empty else 1
            if c.empty:
                if b.amount and can_nogrn and b.item in grn_items:
                    out.append(("no_grn", abs(b.amount), f"{b.item}: billed {b.billed_qty:g} with no receipt note", f"{b.item}~no GRN~0~{b.rate:.2f}~{b.billed_qty:g}~{abs(b.amount):.2f}"))
            elif can_qty:
                keys = list(c["voucher_key"] + "|" + c["item"])
                if linked:   # receipt-note quantity is used up only by confirmed links, so a guess never consumes another bill's GRN
                    left = [(k, max(q - used.get(k, 0.0), 0.0)) for k, q in zip(keys, c["actual_qty"])]
                    recv = sum(q for _, q in left); need = b.billed_qty
                    for k, q in left:
                        t_ = min(q, need); used[k] = used.get(k, 0.0) + t_; need -= t_
                else:
                    recv = float(c["actual_qty"].sum())
                if b.billed_qty > recv + qtol:
                    amt = (b.billed_qty - recv) * b.rate
                    out.append(("qty" + ("" if linked else "_probable"), amt, f"{b.item}: billed {b.billed_qty:g} vs received {recv:g} ({how})", f"{b.item}~GRN {', '.join(c['VOUCHERNUMBER'].astype(str).head(3))}~{recv:g}~{b.rate:.2f}~{b.billed_qty:g}~{amt:.2f}"))
        for o in out: hits.setdefault((b.voucher_key, b.VOUCHERNUMBER, b.PARTYLEDGERNAME, b.txn_date), []).append(o)
    pct = lambda p: 100.0 * cover[p][0] / cover[p][1] if cover.get(p, [0, 0])[1] else 0.0
    process = {}
    for (vk, vno, party, d), o in hits.items():
        real = [x for x in o if x[0] != "no_grn"]; nog = [x for x in o if x[0] == "no_grn"]
        if nog and pct(party) < cov_min:          # receipt notes are not normal practice for this supplier: one process finding, not one per bill
            pr = process.setdefault(party, {"bills": set(), "value": 0.0}); pr["bills"].add(vno); pr["value"] += sum(a for _, a, *_ in nog); nog = []
        o = real + nog
        if not o: continue
        over = sum(a for k, a, _, _ in o if k != "no_grn")
        dn_ = max(dn_amt.get((party, vno), 0.0), dn_amt.get((party, bref.get(vk, "")), 0.0))
        if over and dn_:
            if dn_ >= over - 1:
                F.status.setdefault(f"{ID}_suppressed", []).append(f"{party} bill {vno}: debit note ₹{inr(dn_)} already booked"); o = [x for x in o if x[0] == "no_grn"]
                if not o: continue
                over = 0.0
            else: over -= dn_
        nogrn = sum(a for k, a, _, _ in o if k == "no_grn")
        kinds = sorted({k for k, *_ in o}); at = over + nogrn
        probable_only = all(k.endswith("_probable") or k == "no_grn" for k in kinds)
        sev_ = F.sev(at, "leakage")
        if probable_only: sev_ = "medium" if sev_ in ("high", "critical") else sev_
        F.add(ID, f"{party}: bill {vno} - " + ("; ".join(t for _, _, t, _ in o[:2])) + (f" (+{len(o) - 2} more)" if len(o) > 2 else ""),
              at, over, "UC7." + "+".join(kinds), "Billed more than ordered / received" if over else "Goods billed without a receipt note (unverified)",
              f"Bill {vno} dated {d}: {len(o)} line(s) do not match the PO / receipt note" + (f"; debit note ₹{inr(dn_)} already booked" if dn_ else "")
              + ("; matched by supplier + item only (probable)" if probable_only and over else ""),
              "Real-Tally", "Hold the bill and ask the supplier for a debit note" if over else "Get the receipt note / gate entry for these goods before paying",
              f"UC7|{vk}", risk="leakage", party=str(party), vouchers=str(vno), severity=sev_,
              extra="kinds=" + "+".join(kinds) + f"; impact_basis={'excess billed' if over else 'unverified bill value, not a loss'};rows=" + "|".join(r for *_, r in o))
    for party, pr in sorted(process.items()):
        F.add(ID, f"{party}: receipt notes not used - {len(pr['bills'])} bill(s) (₹{inr(pr['value'])}) entered without a receipt note",
              pr["value"], 0.0, "UC7.process_no_grn", "Receipt notes are not normal practice for this supplier, so goods received cannot be checked against bills",
              f"Only {pct(party):.0f}% of this supplier's bill lines have a receipt note (rules sheet: grn_coverage_pct {cov_min:.0f}%)", "Real-Tally",
              "Decide whether goods from this supplier must be received on a receipt note before the bill is passed", f"UC7|process|{party}",
              risk="control_violation", party=str(party), vouchers=", ".join(sorted(pr["bills"])[:8]), severity="low" if pr["value"] < 500000 else "medium",
              extra=f"subtype=process; kinds=process; impact_basis=control gap, not a loss;rows=")
    if U.get("open_po_checks"):   # switched on per company (rules.yaml > UC7 > open_po_checks: true); off = UC7 as before
        _open_po_and_unbilled(D, F, U, po, grn, bills)     # P2P-20 (enhancement): open POs past due, goods received not billed
    F.status[f"{ID}_kpi"] = {"suppliers_checked": len(cover), "suppliers_with_grn_practice": sum(1 for p in cover if pct(p) >= cov_min)}
    ng = bills[~bills["item"].isin(grn_items)] if grn_items else bills.iloc[0:0]
    if len(ng):
        F.status[f"{ID}_review"] = (f"Not checked: {ng['VOUCHERNUMBER'].nunique()} bill(s) (₹{inr(ng['amount'].abs().sum())}) from {ng['PARTYLEDGERNAME'].nunique()} supplier(s) "
                                    "are for items never received on a receipt note in Tally - goods received cannot be verified for them")
    return ""


def _open_po_and_unbilled(D, F, U, po, grn, bills):
    """Open PO lines past their due date (ordered - received on linked receipt notes) and receipt notes with no bill linked."""
    from common import inr
    asof = D["asof"]; od = int(U.get("po_overdue_days", 7)); gd = int(U.get("grn_unbilled_days", 7))
    if not po.empty:
        rec = grn[grn["order_no"] != ""].groupby(["order_no", "item"])["actual_qty"].sum().to_dict() if not grn.empty else {}
        for (vk, vno, party), g in po.groupby(["voucher_key", "VOUCHERNUMBER", "PARTYLEDGERNAME"]):
            rows, val, due_ = [], 0.0, None
            for r in g.itertuples():
                due = pd.to_datetime(getattr(r, "order_due", "") or r.txn_date, errors="coerce")
                pend = float(r.actual_qty) - rec.get((vno, r.item), 0.0)
                if pend <= 1e-6 or pd.isna(due) or (asof - due).days <= od: continue
                rows.append([r.item, f"{float(r.actual_qty):g}", f"{rec.get((vno, r.item), 0.0):g}", f"{pend:g}", str(due.date()), (asof - due).days]); val += pend * float(r.rate); due_ = due
            if rows:
                F.add(ID, f"{party}: PO {vno} past due - {len(rows)} line(s) pending ({max(x[5] for x in rows)} days late)", val, 0.0, "UC7.open_po",
                      "Purchase order not delivered by the due date", f"PO {vno}: pending ₹{inr(val)}; due {due_.date()}", "Real-Tally",
                      "Delivery follow-up with the supplier; decide whether to cancel / re-source", f"UC7|openpo|{vk}", party=str(party), vouchers=str(vno),
                      risk="working_capital", severity=F.sev(val, "working_capital") if val < 500000 else "medium",
                      extra="kinds=open_po;keys=" + vk + ";impact_basis=not estimated;rows=" + "|".join("~".join(str(c) for c in x) for x in rows))
    if not grn.empty:
        billed = set(bills.loc[bills["tracking_no"] != "", "tracking_no"]) if not bills.empty else set()
        for (vk, vno, party, d), g in grn.groupby(["voucher_key", "VOUCHERNUMBER", "PARTYLEDGERNAME", "txn_date"]):
            age = (asof - pd.to_datetime(d)).days
            if vno in billed or age <= gd: continue
            val = float(g["amount"].abs().sum())
            F.add(ID, f"{party}: receipt note {vno} of {d} not billed ({age} days)", val, 0.0, "UC7.grn_unbilled",
                  "Goods received but no supplier bill booked - liability not recorded", f"{len(g)} line(s), ₹{inr(val)} at PO rates; no purchase bill carries this receipt note",
                  "Real-Tally", "Ask the supplier for the bill; accrue the liability at month end", f"UC7|unbilled|{vk}", party=str(party), vouchers=str(vno),
                  risk="working_capital", extra="kinds=grn_unbilled;keys=" + vk + ";impact_basis=not estimated;rows=" +
                  "|".join(f"{r.item}~{vno}~{float(r.actual_qty):g}~{float(r.rate):.2f}~0~{abs(float(r.amount)):.2f}" for r in g.itertuples()))


def prepare(f, x):
    sub = x["sub"]; p = f.party; co = x["co"]; inr = x["inr"]
    rows = [r.split("~") for r in sub(f, "rows").split("|") if r]
    checks = [{"check": "Bill vs PO and receipt note", "result": f.evidence_summary, "source": "Real-Tally"}]
    _k = set(sub(f, "kinds").split("+"))
    t = {"columns": ["Item", "PO / receipt note", "PO rate or qty received", "Billed rate ₹", "Billed qty", "Excess ₹"],
         "rows": rows if _k == {"open_po"} else [[a, b, c, inr(float(d)), e, inr(float(g))] for a, b, c, d, e, g in rows]}
    kinds = set(sub(f, "kinds").split("+"))
    if kinds == {"open_po"}:
        t = {"columns": ["Item", "Ordered", "Received", "Pending", "Due date", "Days late"], "rows": rows}
        A = {"type": "delivery_followup", "type_label": "Delivery follow-up to supplier", "recipients": [x["party_rcpt"](x["C"], p)], "cc": [x["role"](x["S"], "purchase_head")], "table": t,
             "subject": f"PO {f.voucher_refs}: delivery overdue",
             "body": f"Dear {p},\n\nThe following items on our purchase order {f.voucher_refs} are past the delivery date:\n{{TABLE}}\n\nPlease confirm the dispatch date (with LR / vehicle details).\nReply: {{RESPOND}}\n\nPurchase, {co}",
             "responses": ["Dispatch date confirmed", "Cannot supply - cancel PO"], "after": "Follow-up sent to the supplier", "followup_days": 3,
             "automation": "Closes when a receipt note against this PO is entered in Tally", "closure": "A receipt note against the PO appears in Tally, or the PO is cancelled"}
        return A, checks, "Purchase order overdue"
    if kinds == {"grn_unbilled"}:
        A = {"type": "grn_unbilled", "type_label": "Bill request / month-end accrual", "recipients": [x["party_rcpt"](x["C"], p)], "cc": [x["role"](x["S"], "accounts_payable")], "table": t,
             "subject": f"Invoice pending for goods received - {f.voucher_refs}",
             "body": f"Dear {p},\n\nWe received the goods below but have not received your invoice:\n{{TABLE}}\n\nPlease send the tax invoice so that it is booked and paid on time.\n\nRegards,\nAccounts, {co}",
             "responses": ["Invoice received", "Supplier says already sent"], "after": "Request sent; AP to accrue at month end", "followup_days": 5,
             "automation": "Closes when a purchase bill with this receipt note is booked in Tally", "closure": "A purchase bill carrying this receipt note appears in Tally"}
        return A, checks, "Goods received, bill not booked"
    if "process" in kinds:      # internal: receipt notes are not used for this supplier
        A = {"type": "grn_process_note", "type_label": "Receipt-note practice (internal)", "recipients": [x["role"](x["S"], "finance_head")], "cc": [x["role"](x["S"], "accounts_payable")],
             "table": {"columns": ["Supplier", "Bills without a receipt note", "Value ₹"], "rows": [[p, f.voucher_refs, inr(float(f.amount_at_stake))]]},
             "subject": f"Receipt notes not used for {p}",
             "body": f"Hi,\n\nBills from {p} are entered without receipt notes, so goods received cannot be checked against the bills:\n{{TABLE}}\n\n{f.evidence_summary}.\nPlease decide whether goods from this supplier must be received on a receipt note (or gate entry) before the bill is passed.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
             "responses": ["Receipt notes from now on", "Not needed for this supplier"], "after": "Note sent to the finance head", "followup_days": 30,
             "automation": "Needs a person to finish (process decision)", "closure": "The decision is recorded, or later bills from this supplier have receipt notes"}
        return A, checks, "Receipt notes are not used for this supplier"
    if kinds <= {"no_grn"}:     # internal: confirm the goods were received before paying - nothing is claimed from the supplier
        A = {"type": "grn_check", "type_label": "Goods-received check (internal)", "recipients": [x["role"](x["S"], "warehouse")], "cc": [x["role"](x["S"], "accounts_payable")], "table": t,
             "subject": f"Confirm goods received - bill {f.voucher_refs} from {p}",
             "body": f"Hi,\n\nBill {f.voucher_refs} from {p} has no receipt note in Tally for these items:\n{{TABLE}}\n\nPlease confirm the goods were received (receipt note, gate entry or delivery challan) before the bill is paid.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
             "responses": ["Received - receipt note entered", "Not received - hold the bill"], "after": "Check sent to the warehouse; AP copied", "followup_days": 5,
             "automation": "Needs a person to finish (warehouse confirms)", "closure": "A receipt note for these items appears in Tally, or the decision is recorded"}
        return A, checks, "Goods billed without a receipt note"
    A = {"type": "debit_note_request", "recipients": [x["party_rcpt"](x["C"], p)], "cc": [x["role"](x["S"], "accounts_payable")], "table": t,
         "subject": f"Bill {f.voucher_refs}: difference with our order / goods received",
         "body": f"Dear {p},\n\nYour bill {f.voucher_refs} does not match our purchase order / goods received:\n{{TABLE}}\n\nPlease send a debit note / revised bill for the difference. The bill is on hold until then.\n\nRegards,\nAccounts, {co}",
         "responses": ["Debit note received", "Supplier disputes"], "after": "Bill on hold; request sent to the supplier", "followup_days": 10,
         "automation": "Closes when a debit note from this supplier is booked in Tally", "closure": "A debit note against this bill appears in Tally, or the decision is recorded"}
    return A, checks, "Bill does not match PO / receipt note"
