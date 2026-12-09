"""
UC65 - Society non-member income, GST and tax credits (housing society).

nonmember_income_as_maintenance  receipts credited straight to a member-income ledger with no member ledger in the voucher (money
                                 from a non-member booked as a member contribution); grossed up for TDS from Form 26AS
gst_above_limit                  member bills whose contribution (bill less interest) is above gst_member_limit_rs with no GST
rcm_security                     security services from a supplier whose PAN shows it is not a body corporate: GST under reverse
                                 charge, vs the reverse-charge tax in GSTR-3B
blocked_itc_food                 input tax taken on food / catering bills (blocked credit)
rule42_reversal                  input credit claimed vs exempt share of outward supplies in GSTR-3B (common credit not reversed)
sponsorship_gst_forward          sponsorship invoiced to a body corporate with output GST (reverse charge applies)
tds_credit_not_booked            TDS in Form 26AS above the TDS receivable booked this year
Data: Tally; registers society_bills, gstr3b_summary, form26as.
"""
import re, collections
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC65"
WHY = "GST / income-tax exposure"
LABEL = "Tax"
BODY_CORP = r"(?i)\b(pvt|private|ltd|limited|llp|corporation|bank)\b"


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID); asof = S["asof"]; fy0 = S["fy0"]; C = S["C"]
    L = D["L_live"]; v = D["live"].drop_duplicates("voucher_key").set_index("voucher_key"); vno = S["vno"]; lp = D["lp"]
    gst = float(U.get("gst_rate_pct", 18)) / 100
    tax = {l for l, g in lp.items() if g == "Duties & Taxes"}
    inp = {l for l in tax if re.search(r"(?i)input|itc", l)}; out = {l for l in tax if re.search(r"(?i)output", l)}
    mem = set(S["members"])
    as26 = Y.reg(ctx, "form26as")
    # non-member income booked as maintenance
    mi = {l for l in lp if re.search(C["member_income_regex"], l) and lp[l] in ("Direct Incomes", "Indirect Incomes", "Income")}
    rc = L[(L["BASETYPE"] == "Receipt") & L["ledger"].isin(mi) & (L["a"] > 0)]
    rc = rc[~rc["voucher_key"].isin(set(L[L["ledger"].isin(mem)]["voucher_key"]))]
    if len(rc):
        by = collections.defaultdict(list)
        for r in rc.itertuples():
            nar = str(v.at[r.voucher_key, "NARRATION"]) if r.voucher_key in v.index else ""
            m = re.search(r"(?i)(?:from|by)\s+([A-Z][A-Za-z0-9&.\- ]+?)(?:\s+-|\s+(?:neft|rtgs|imps|utr|ref|for)\b|$)", nar)
            by[m.group(1).strip() if m else "Unnamed payer"].append(r)
        for payer, rs in by.items():
            got = sum(x.a for x in rs); gross = got; note = ""
            if as26 is not None:
                cd, ca, ct = Y.c(as26, "deductor", "name"), Y.c(as26, "amount", "amount_paid"), Y.c(as26, "tds")
                t = as26[as26[cd].astype(str).str.lower().str.contains(re.escape(payer.split()[0].lower()))] if cd else as26.iloc[0:0]
                if len(t) and ca and ct and t[ca].map(Y.n).sum():
                    rate = t[ct].map(Y.n).sum() / t[ca].map(Y.n).sum(); gross = got / (1 - rate); note = f" Grossed up for TDS at {rate * 100:.0f}% (Form 26AS)."
            d0, d1 = min(x.d for x in rs), max(x.d for x in rs)
            Y.add(F, ctx, ID, "nonmember_income_as_maintenance", f"Income from {payer} (₹{inr(gross)}, {d0:%b}-{d1:%b-%Y}) booked as maintenance - GST ₹{inr(gross * gst)} due",
                  gross * gst, 0.0, "Non-member income credited to a member-contribution ledger", f"{len(rs)} receipts (₹{inr(got)}) credited to {', '.join(sorted({x.ledger for x in rs}))} with no member ledger. "
                  f"Money from a non-member is not a member contribution (no mutuality): taxable, with a GST invoice.{note}", "Tally + Form 26AS",
                  "Raise GST invoices, move the income to a non-member income ledger, pay the GST with interest", payer, party=payer,
                  vouchers=", ".join(vno.get(x.voucher_key, "") for x in rs[:6]), severity="high", risk="control_violation",
                  cols=["Receipt", "Date", "Amount ₹"], rows=[[vno.get(x.voucher_key, ""), str(x.d.date()), inr(x.a)] for x in rs])
    # member bills above the GST limit
    bl = Y.reg(ctx, "society_bills")
    if bl is None: Y.need(ctx, F, ID, "member bills register (bill amount, interest, GST)", "society_bills")
    else:
        lim = float(U.get("gst_member_limit_rs", 7500))
        bf, bn, ba, bi, bg = Y.c(bl, "flat", "unit"), Y.c(bl, "bill_no", "bill"), Y.c(bl, "bill_amount", "amount", "total"), Y.c(bl, "interest"), Y.c(bl, "gst")
        if bg:
            B = pd.DataFrame({"flat": bl[bf].astype(str), "no": bl[bn], "c": bl[ba].map(Y.n) - (bl[bi].map(Y.n) if bi else 0), "g": bl[bg].map(Y.n)})
            for fl, g in B[(B["c"] > lim) & (B["g"] == 0)].groupby(B["flat"].map(Y.fk)):
                tx = round(g["c"].sum() * gst, 2); f0 = g["flat"].iloc[0]
                Y.add(F, ctx, ID, "gst_above_limit", f"{f0}: monthly contribution above ₹{inr(lim)} in {len(g)} bills but no GST charged - ₹{inr(tx)} GST exposure", tx, 0.0,
                      "GST flag not switched on in the billing system", f"Contribution per bill up to ₹{inr(g['c'].max())}. Per CBIC Circular 109/28/2019, GST applies to the full amount once it is above "
                      f"₹{inr(lim)} a month per member (when the society's turnover is above ₹20 lakh). A contrary court view exists; the GST advisor decides.",
                      "Member bills", "GST advisor to review; switch on GST for these flats if confirmed", fl, party=S["by_flat"].get(fl, ""), flat=f0, severity="high", risk="control_violation",
                      cols=["Bill", "Contribution ₹", f"GST @{gst * 100:.0f}% ₹"], rows=[[x.no, inr(x.c), f"{x.c * gst:,.2f}"] for x in g.itertuples()])
        else: Y.need(ctx, F, ID, "GST column in the member bills register", "society_bills")
    # supplier side
    led = S["led"]; vendors = [l for l, g in lp.items() if g == "Sundry Creditors"]
    exp = {l for l, g in lp.items() if g in ("Direct Expenses", "Indirect Expenses")}
    g3 = Y.reg(ctx, "gstr3b_summary")
    if g3 is None: Y.need(ctx, F, ID, "GSTR-3B summary (taxable, exempt, reverse charge, ITC claimed and reversed)", "gstr3b_summary")
    rcm_paid = sum(Y.n(x) for x in g3[Y.c(g3, "3_1_d", "inward_supplies_liable", "reverse_charge", "rcm")]) if g3 is not None and Y.c(g3, "3_1_d", "inward_supplies_liable", "reverse_charge", "rcm") else None
    sec = re.compile(U.get("security_ledger_regex", r"(?i)security"))
    for vend in vendors:
        pan = str(led.at[vend, "INCOMETAXNUMBER"]) if vend in led.index and "INCOMETAXNUMBER" in led else ""
        ks = L[(L["ledger"] == vend) & (L["a"] > 0)]["voucher_key"].unique()
        V_ = L[L["voucher_key"].isin(ks)]
        base = -V_[V_["ledger"].map(lambda l: bool(sec.search(l)) and l in exp) & (V_["a"] < 0)]["a"].sum()
        if base > 0 and len(pan) == 10 and pan[3].upper() in "PFHAT":
            itc = -V_[V_["ledger"].isin(inp) & (V_["a"] < 0)]["a"].sum()
            kind = {"P": "an individual (proprietorship)", "F": "a firm", "H": "an HUF", "A": "an AOP", "T": "a trust"}[pan[3].upper()]
            Y.add(F, ctx, ID, "rcm_security", f"Security services from {vend} ({kind}): GST ₹{inr(base * gst)} payable under reverse charge" + (f"; ₹{inr(itc)} credit taken on the agency's GST" if itc else ""),
                  base * gst, 0.0, "Agency invoices with GST and the society pays it; the supplier's constitution was not checked",
                  f"PAN {pan[:3]}X{pan[4:]} - 4th letter '{pan[3]}' = {kind}, not a body corporate. Security services to a registered person are under reverse charge "
                  f"(Notification 13/2017-CT(R), entry 14). Taxable value ₹{inr(base)}." + (f" GSTR-3B reverse-charge tax ₹{inr(rcm_paid)}." if rcm_paid is not None else ""),
                  "Tally vendor master + GSTR-3B", "GST advisor: pay the reverse-charge GST, stop paying GST to the agency, recover it", vend + "|rcm", party=vend,
                  vouchers=", ".join(vno.get(k, "") for k in ks[:4]), severity="critical", risk="control_violation")
        food = re.compile(U.get("food_regex", r"(?i)cater|food|beverage"))
        for k in ks:
            nar = str(v.at[k, "NARRATION"]) if k in v.index else ""
            x = L[L["voucher_key"] == k]; itc = -x[x["ledger"].isin(inp) & (x["a"] < 0)]["a"].sum()
            if itc > 0 and (food.search(nar) or any(food.search(l) for l in x["ledger"])):
                Y.add(F, ctx, ID, "blocked_itc_food", f"Credit ₹{inr(itc)} taken on food / catering ({vno.get(k, '')}, {vend}) - blocked u/s 17(5)", itc, 0.0, "Blocked credit claimed",
                      f"Bill: '{nar[:90]}'. Section 17(5)(b)(i) blocks input tax on food, beverages and outdoor catering.", "Tally", "Reverse the credit: Dr expense / Cr input GST",
                      k, party=vend, vouchers=vno.get(k, ""), severity="medium", risk="control_violation")
    # common credit
    if g3 is not None:
        cex, ctx_, citc, crev = (Y.c(g3, "3_1_c", "nil_exempt", "exempt"), Y.c(g3, "3_1_a_taxable", "taxable_outward", "taxable"), Y.c(g3, "4_a_5", "itc_all_other", "itc"),
                                 Y.c(g3, "4_b", "itc_reversed", "reversed"))
        if cex and ctx_ and citc:
            ex, tx, itc3 = g3[cex].map(Y.n).sum(), g3[ctx_].map(Y.n).sum(), g3[citc].map(Y.n).sum(); rev = g3[crev].map(Y.n).sum() if crev else 0.0
            share = ex / (ex + tx) if ex + tx else 0
            need = itc3 * share - rev
            if need > 1:
                Y.add(F, ctx, ID, "rule42_reversal", f"Common input credit not reversed for exempt member contributions - ₹{inr(need)} at risk ({share * 100:.1f}% exempt)", need, 0.0,
                      "Full credit claimed although most outward supplies are exempt", f"GSTR-3B: exempt ₹{inr(ex)}, taxable ₹{inr(tx)}, credit claimed ₹{inr(itc3)}, reversed ₹{inr(rev)}. "
                      "Credit on common services used for exempt member contributions is reversed in that ratio (s.17(2), Rule 42).", "GSTR-3B",
                      "GST advisor to compute and reverse the common credit (with interest)", "rule42", party="GST - input credit", severity="critical", risk="control_violation")
    # sponsorship invoiced with GST to a body corporate
    for k in X.vlive(D, "Sales")["voucher_key"]:
        nar = str(v.at[k, "NARRATION"]); party = str(v.at[k, "PARTYLEDGERNAME"])
        x = L[L["voucher_key"] == k]; og = x[x["ledger"].isin(out)]["a"].sum()
        if og > 0 and re.search(r"(?i)sponsor", nar + " " + " ".join(x["ledger"])) and re.search(BODY_CORP, party):
            Y.add(F, ctx, ID, "sponsorship_gst_forward", f"Sponsorship to {party} invoiced with ₹{inr(og)} GST - sponsorship to a body corporate is under reverse charge", og, 0.0,
                  "Forward charge used for a reverse-charge supply", "Notification 13/2017-CT(R) entry 4: sponsorship to a body corporate or firm - the recipient pays the tax.",
                  "Tally", "Issue a credit note for the tax and re-invoice under reverse charge", k, party=party, vouchers=vno.get(k, ""), severity="low", risk="control_violation")
    # TDS credits
    if as26 is None: Y.need(ctx, F, ID, "Form 26AS / AIS (TDS credits)", "form26as")
    else:
        cd, ct, cdt = Y.c(as26, "deductor", "name"), Y.c(as26, "tds"), Y.c(as26, "date")
        A = as26 if not cdt else as26[as26[cdt].map(Y.todate).between(fy0, asof)]
        tot = A[ct].map(Y.n).sum() if ct else 0.0
        tr = [l for l in lp if re.search(r"(?i)tds (receivable|recoverable)|tax deducted.*receivable|advance tax", l)]
        booked = -L[L["ledger"].isin(tr) & (L["a"] < 0) & (L["d"] >= fy0)]["a"].sum()
        if tot - booked > 1:
            by = A.groupby(cd)[ct].apply(lambda s: s.map(Y.n).sum()).to_dict() if cd else {}
            Y.add(F, ctx, ID, "tds_credit_not_booked", f"TDS credits ₹{inr(tot - booked)} in Form 26AS not in the books", tot - booked, tot - booked, "Income booked net of TDS",
                  "Form 26AS: " + "; ".join(f"{k} ₹{inr(x)}" for k, x in by.items()) + f". Books: TDS receivable ₹{inr(booked)} this year.", "Form 26AS + Tally",
                  "Book the TDS receivable and the gross income", "26as", party="Income-tax - TDS credit", severity="medium", risk="leakage",
                  cols=["Deductor", "TDS ₹"], rows=[[k, inr(x)] for k, x in by.items()])
    return ""


SPECS = {
    "nonmember_income_as_maintenance": dict(type="gst_invoice_raise", label="GST on non-member income", to="accountant", cc=["gst_advisor"], ask="Raise GST invoices for this income, move it to a non-member income ledger and pay the GST.",
                                            responses=["Invoices raised and GST paid", "Advisor view recorded"], days=10),
    "gst_above_limit": dict(type="gst_review", label="GST on member bills", to="gst_advisor", cc=["treasurer"], ask="Confirm whether GST applies to these bills; if so, switch it on and pay the tax.", responses=["GST applied", "Not applicable - reason recorded"], days=10),
    "rcm_security": dict(type="rcm_payment", label="Reverse-charge GST", to="gst_advisor", cc=["treasurer"], ask="Compute and pay the reverse-charge GST; stop paying GST to the agency and recover what was paid.",
                         responses=["Paid under reverse charge", "Not applicable - reason recorded"], days=10),
    "blocked_itc_food": dict(type="gst_books_correction", label="Reverse blocked credit", to="accountant", cc=["gst_advisor"], ask="Reverse the blocked credit in the books and in the next GSTR-3B.", responses=["Reversed", "Not blocked - reason recorded"], days=10),
    "rule42_reversal": dict(type="gst_review", label="Common credit reversal", to="gst_advisor", cc=["treasurer"], ask="Compute the common-credit reversal and reverse it with interest.", responses=["Reversed", "Computed - nil"], days=15),
    "sponsorship_gst_forward": dict(type="gst_books_correction", label="Sponsorship under reverse charge", to="gst_advisor", cc=["accountant"], ask="Issue a credit note for the tax and re-invoice under reverse charge.", responses=["Corrected", "Not applicable"], days=15),
    "tds_credit_not_booked": dict(type="journal", label="Book TDS credit", to="accountant", cc=["treasurer"], ask="Book the TDS receivable and the gross income for each credit.", responses=["Booked", "Already booked - reference given"], days=10),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["gst_above_limit"]), LABEL)
