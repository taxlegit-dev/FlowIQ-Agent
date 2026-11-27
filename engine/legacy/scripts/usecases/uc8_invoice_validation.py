"""
UC8 - Customer invoice rejection risk: errors a customer rejects an invoice for, caught before it is sent / chased.

Checks (each runs only when its data exists in Tally; otherwise reported as Missing, never assumed):
  * customer GSTIN missing or invalid for a registered customer (B2B invoice the customer cannot claim)
  * tax charged does not fit the place of supply (IGST vs CGST+SGST)
  * invoice rate differs from the customer's Sales Order (Order No. on the line, else the latest order for that item)
  * invoice rate differs from the price list (when price levels exist)
  * customer PO number missing on the invoice - only when the owner sets require_customer_po = true in the rules sheet
One finding per invoice; amount at stake = the invoice value (cash blocked if rejected) or the rate difference.
"""
import re
import pandas as pd

ID = "UC8"
WHY = "invoice the customer may reject"
REG = re.compile(r"^(regular|composition)", re.I)        # the ledger says the customer is GST-registered


def detect(D, F, ctx):
    from run_usecases import fnum
    from common import inr, cdir, read_csv
    import gst2b_recon as gr
    U = ctx.thresholds(ID); rtol = float(U.get("rate_tolerance_pct", 1)) / 100; need_po = str(U.get("require_customer_po", "")).lower() in ("true", "yes", "1")
    v = D["live"]; v = v[v["BASETYPE"] == "Sales"].copy()
    if v.empty: return "No sales invoices"
    led = D["ledgers"].set_index("NAME") if "NAME" in D["ledgers"] else pd.DataFrame()
    co = read_csv(cdir(ctx.cid, "data", "masters", "company.csv"))
    cv = lambda k: (str(co[k].iloc[0]).strip() if not co.empty and k in co and isinstance(co[k].iloc[0], str) else "")
    own_state, own_gstin = cv("STATENAME"), cv("GSTREGISTRATIONNUMBER")
    G = D["gst_lines"]; G = G[G["voucher_key"].isin(set(v["voucher_key"]))]
    heads = G.groupby("voucher_key")["tax_head"].agg(lambda s: set(str(x).upper() for x in s)) if not G.empty else pd.Series(dtype=object)
    taxv = G.assign(a=G["amount"].map(fnum).abs()).groupby("voucher_key")["a"].sum() if not G.empty else pd.Series(dtype=float)
    I = D["inventory_lines"]; I = I[I["voucher_key"].isin(set(v["voucher_key"]))].copy() if not I.empty else I
    if not I.empty:
        for c_ in ("rate", "billed_qty", "amount", "discount_pct"): I[c_ + "_n"] = I[c_].map(fnum) if c_ in I else 0.0
    so = D["live"][D["live"]["BASETYPE"] == "Sales Order"][["voucher_key", "VOUCHERNUMBER", "PARTYLEDGERNAME", "txn_date"]]
    SO = D["inventory_lines"].drop(columns=[c for c in so.columns if c != "voucher_key" and c in D["inventory_lines"].columns]).merge(so, on="voucher_key") if not so.empty and not D["inventory_lines"].empty else pd.DataFrame()
    pl = read_csv(cdir(ctx.cid, "data", "masters", "price_lists.csv"))
    if not own_gstin: return "Missing: the company's own GSTIN is not in the stored Tally data - GST checks not run"
    ok_gstin, _ = ctx.check(ID, "header_checks"); ok_tax, _ = ctx.check(ID, "tax_type")
    ok_so, _ = ctx.check(ID, "rate_vs_order"); ok_pl, _ = ctx.check(ID, "rate_vs_price_list")
    review = []
    # item GST rate learnt from the company's own single-item invoices (Tally's stock items carry no rate in the stored data)
    item_rate = {}
    if not I.empty and len(taxv):
        one = I.groupby("voucher_key").filter(lambda g: g["item"].nunique() == 1)
        r_ = one.groupby("voucher_key").agg(item=("item", "first"), base=("amount_n", lambda s: s.abs().sum()))
        r_["rate"] = (r_.index.map(lambda k: taxv.get(k, 0.0)) / r_["base"] * 100).round(0)
        for it, g in r_[r_["base"] > 0].groupby("item"):
            m = g["rate"].mode()
            if len(m) and (g["rate"] == m.iloc[0]).mean() >= 0.8 and len(g) >= 3: item_rate[it] = float(m.iloc[0])
    # e-invoice / e-way bill fields: checked only if the stored Tally data carries them
    irn_col = next((c for c in v.columns if re.fullmatch(r"(?i)irn|irnno|einvoice.*|.*irn.*", c)), None)
    ewb_col = next((c for c in v.columns if re.search(r"(?i)eway|ewb", c)), None)
    if not irn_col: review.append("Missing: e-invoice IRN is not in the stored Tally data - e-invoice check not run")
    if not ewb_col: review.append("Missing: e-way bill number is not in the stored Tally data - e-way bill check not run")
    einv_min = fnum(U.get("einvoice_min_value", 0))
    # invoice numbering: the same number used twice (not cancelled) in a voucher type
    dupno = v.groupby(["VOUCHERTYPENAME", "VOUCHERNUMBER"])["voucher_key"].apply(list)
    dup_keys = {k: vn for (vt, vn), ks in dupno.items() if len(ks) > 1 for k in ks}
    gaps = []
    for vt, g in v.groupby("VOUCHERTYPENAME"):
        m = g["VOUCHERNUMBER"].astype(str).str.extract(r"^(.*?)(\d+)(\D*)$")
        for (pre, suf), gg in m.dropna().assign(n=lambda x: x[1].astype(int)).groupby([0, 2]):
            ns = sorted(set(gg["n"])); allv = D["vouchers"]
            miss = [n for n in range(ns[0], ns[-1]) if n not in set(ns)]
            if miss: gaps.append(f"{vt} {pre}*{suf}: {len(miss)} number(s) missing (e.g. {', '.join(str(x) for x in miss[:5])})")
    if gaps: review.append("Invoice series gaps (check for deleted invoices): " + "; ".join(gaps[:5]))
    missing_state = 0
    def lv(L, k): return str(L.get(k) or "").strip() if L is not None else ""
    led = led[~led.index.duplicated()] if not led.empty else led
    for r in v.itertuples():
        p = r.PARTYLEDGERNAME; L = led.loc[p] if p in led.index else None
        regtype = lv(L, "GSTREGISTRATIONTYPE")
        gst = (r.PARTYGSTIN.strip() if isinstance(r.PARTYGSTIN, str) else "") or lv(L, "PARTYGSTIN")
        if gst.upper() == "URP": gst = ""
        h = heads.get(r.voucher_key, set()) if len(heads) else set()
        val = fnum(r.total_debit); issues = []
        if ok_gstin and h and own_gstin:
            if gst and not gr.gstin_valid(gst): issues.append(("gstin", val, f"customer GSTIN {gst} fails the GSTIN check"))
            elif not gst and REG.search(regtype): issues.append(("gstin", val, f"customer GSTIN missing (ledger says {regtype})"))
        if ok_tax and h and own_gstin:
            pos = (r.PLACEOFSUPPLY.strip() if isinstance(r.PLACEOFSUPPLY, str) else "") or lv(L, "LEDSTATENAME")
            if pos and own_state: inter = pos.lower() != own_state.strip().lower()
            elif gst[:2].isdigit() and own_gstin[:2].isdigit(): inter = gst[:2] != own_gstin[:2]
            else: inter = None; missing_state += 1
            if inter is True and ("CGST" in h or "SGST" in h) and "IGST" not in h: issues.append(("tax", val, f"place of supply {pos or gst[:2]} is another state but CGST+SGST charged (IGST expected)"))
            if inter is False and "IGST" in h and not ("CGST" in h or "SGST" in h): issues.append(("tax", val, f"place of supply {pos} is the company's own state but IGST charged (CGST+SGST expected)"))
        if need_po and not (isinstance(r.REFERENCE, str) and r.REFERENCE.strip()): issues.append(("po_ref", val, "customer PO number missing on the invoice"))
        if gst and irn_col and val >= einv_min and not str(getattr(r, irn_col, "") or "").strip(): issues.append(("einvoice", val, "B2B invoice without an e-invoice IRN"))
        if r.voucher_key in dup_keys: issues.append(("dup_no", val, f"invoice number {dup_keys[r.voucher_key]} is used on more than one invoice"))
        rows = []
        lines = I[I["voucher_key"] == r.voucher_key] if not I.empty else I
        if len(lines):
            # arithmetic: qty x rate (less discount) = line value; tax = sum of (line value x the item's usual GST rate)
            for l in lines.itertuples():
                calc = l.billed_qty_n * l.rate_n * (1 - (l.discount_pct_n or 0) / 100)
                if l.rate_n and l.billed_qty_n and abs(abs(l.amount_n) - calc) > max(1.0, 0.005 * calc):
                    issues.append(("arith", abs(abs(l.amount_n) - calc), f"{l.item}: {l.billed_qty_n:g} x {inr(l.rate_n)} = ₹{inr(calc)} but the line shows ₹{inr(abs(l.amount_n))}"))
            known = lines[lines["item"].isin(item_rate)]
            if len(known) == len(lines) and r.voucher_key in taxv.index:
                exp_tax = float(sum(abs(a) * item_rate[i] / 100 for i, a in zip(known["item"], known["amount_n"])))
                chg = float(taxv[r.voucher_key])
                if abs(chg - exp_tax) > max(10.0, 0.01 * exp_tax):
                    issues.append(("gst_rate", abs(chg - exp_tax), f"GST charged ₹{inr(chg)} vs ₹{inr(exp_tax)} at the items' usual rates ({', '.join(sorted({f'{item_rate[i]:g}%' for i in known['item']}))})"))
        if len(lines) and (ok_so or ok_pl):
            for l in lines.itertuples():
                rate, qty = l.rate_n, l.billed_qty_n
                if ok_so and not SO.empty:
                    ono = str(getattr(l, "order_no", "") or "").replace("Not Applicable", "").strip()
                    c = SO[(SO["item"] == l.item) & (SO["VOUCHERNUMBER"] == ono)]; probable = False
                    if c.empty: c = SO[(SO["item"] == l.item) & (SO["PARTYLEDGERNAME"] == p) & (SO["txn_date"] <= r.txn_date)].sort_values("txn_date").tail(1); probable = True
                    if not c.empty:
                        orate = fnum(c["rate"].iloc[0])
                        if orate > 0 and abs(rate - orate) > orate * rtol:
                            d = abs(rate - orate) * qty; hi_ = rate > orate; tag = " (probable: latest order for this item)" if probable else ""
                            issues.append(("rate_above_order" if hi_ else "rate_below_order", d,
                                           f"{l.item}: rate {inr(rate)} {'above' if hi_ else 'below'} order {c['VOUCHERNUMBER'].iloc[0]} {inr(orate)}{tag}"))
                            rows.append(f"{l.item}~order {c['VOUCHERNUMBER'].iloc[0]}{' (probable)' if probable else ''}~{orate:.2f}~{rate:.2f}~{qty:g}"); continue
                if ok_pl and not pl.empty and "item" in pl and "rate" in pl:
                    c = pl[pl["item"] == l.item]
                    if not c.empty:
                        prate = fnum(c["rate"].iloc[0])
                        if prate > 0 and abs(rate - prate) > prate * rtol:
                            d = abs(rate - prate) * qty; hi_ = rate > prate
                            issues.append(("rate_above_list" if hi_ else "rate_below_list", d, f"{l.item}: rate {inr(rate)} {'above' if hi_ else 'below'} price list {inr(prate)}"))
                            rows.append(f"{l.item}~price list~{prate:.2f}~{rate:.2f}~{qty:g}")
        if not issues: continue
        kinds = sorted({k for k, *_ in issues})
        hdr = any(k in ("gstin", "tax", "po_ref", "einvoice", "dup_no") for k in kinds)
        reject = hdr or any(k in ("rate_above_order", "rate_above_list", "arith", "gst_rate") for k in kinds)
        below = sum(a for k, a, _ in issues if k in ("rate_below_order", "rate_below_list"))
        at = val if hdr else sum(a for k, a, _ in issues if k not in ("gstin", "tax", "po_ref", "einvoice", "dup_no"))
        impact = below   # under-billing is real margin given away; rejection risk has no estimated rupee impact
        probable_only = "probable" in " ".join(t for *_, t in issues) and not hdr
        sev_ = F.sev(at, "working_capital")
        if probable_only: sev_ = "medium" if sev_ in ("high", "critical") else sev_
        F.add(ID, f"{p}: invoice {r.VOUCHERNUMBER} - " + "; ".join(t for *_, t in issues[:2]) + (f" (+{len(issues) - 2} more)" if len(issues) > 2 else ""),
              at, impact, "UC8." + "+".join(kinds),
              "Invoice details the customer will check do not match" if reject else "Invoiced below the agreed order / price list rate (margin given away)",
              f"Invoice {r.VOUCHERNUMBER} dated {r.txn_date}, ₹{inr(val)}", "Real-Tally",
              "Correct the invoice (or issue a credit note) before it is sent / chased" if reject else "Sales head to confirm the lower rate was approved; else raise a supplementary invoice",
              f"UC8|{r.voucher_key}", risk="working_capital", party=str(p), vouchers=str(r.VOUCHERNUMBER), severity=sev_,
              extra="kinds=" + "+".join(kinds) + f";direction={'reject' if reject else 'below'};impact_basis={'under-billed amount' if impact else 'payment at risk, not estimated'};issues=" + "|".join(t.replace(";", ",") for *_, t in issues) + ";rows=" + "|".join(rows))
    if missing_state: review.append(f"Missing: place of supply / customer state not in Tally for {missing_state} GST invoice(s) - tax type not checked for them")
    if review: F.status[f"{ID}_review"] = " · ".join(review)
    return ""


def prepare(f, x):
    sub = x["sub"]; p = f.party; co = x["co"]; inr = x["inr"]
    issues = [i for i in sub(f, "issues").split("|") if i]
    if sub(f, "direction") == "below":     # under-billing: a margin question for the sales head, not a correction the customer asked for
        t = {"columns": ["What was invoiced below the agreed rate"], "rows": [[i] for i in issues]}
        checks = [{"check": "Invoice rate vs order / price list", "result": f.evidence_summary, "source": "Real-Tally"}]
        A = {"type": "margin_review", "type_label": "Under-billing review (internal)", "recipients": [x["role"](x["S"], "sales_head")], "cc": [x["role"](x["S"], "finance_head")], "table": t,
             "subject": f"Invoice {f.voucher_refs} for {p}: billed below the agreed rate",
             "body": f"Hi,\n\nInvoice {f.voucher_refs} for {p} was billed below the order / price list:\n{{TABLE}}\n\nUnder-billed by ₹{inr(float(f.expected_impact))}. Please confirm the lower rate was approved; if not, a supplementary invoice can be raised.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
             "responses": ["Lower rate was approved", "Raise supplementary invoice"], "after": "Review sent to the sales head", "followup_days": 7,
             "automation": "Needs a person to finish (sales head decides)", "closure": "The decision is recorded, or a supplementary invoice is booked in Tally"}
        return A, checks, "Invoiced below the agreed rate"
    t = {"columns": ["What the customer will check"], "rows": [[i] for i in issues]}
    checks = [{"check": "Invoice details", "result": f.evidence_summary, "source": "Real-Tally"}]
    A = {"type": "invoice_correction", "recipients": [x["role"](x["S"], "accountant")], "cc": [x["role"](x["S"], "sales_owner")], "table": t,
         "subject": f"Invoice {f.voucher_refs} for {p}: correct before it is sent / chased",
         "body": f"Hi,\n\nInvoice {f.voucher_refs} for {p} may be rejected by the customer:\n{{TABLE}}\n\nPlease correct it in Tally (or issue a credit note and a fresh invoice) before it is sent or chased.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
         "responses": ["Corrected in Tally", "Correct as is"], "after": "Task sent to the accountant and the sales owner", "followup_days": 5,
         "automation": "Needs a person to finish (correction in Tally)", "closure": "The invoice is altered or a credit note is booked, or the decision is recorded"}
    return A, checks, "Invoice may be rejected"
