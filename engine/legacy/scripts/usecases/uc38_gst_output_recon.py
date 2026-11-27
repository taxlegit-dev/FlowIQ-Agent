"""
UC38 - GST three-way reconciliation: books vs GSTR-1 vs GSTR-3B (R2R-16). Code is needed: the books are summed month by month and
tied to both returns.

Books per month: taxable value (sales ledgers on sales vouchers, less returns), output tax (output GST ledgers on sales / credit
notes) and input credit (input GST ledgers debited on purchases and expense bills). Returns: the company's GSTR-1 summary
(evidence type gstr1_summary) and GSTR-3B summary (gstr3b_summary).
  books vs GSTR-1 (invoice left out / reported twice - the invoice whose tax equals the gap is named);
  GSTR-1 vs GSTR-3B output tax (tax short-paid in 3B);
  GSTR-3B input credit vs books (credit over-claimed). The input side vs GSTR-2B is UC6.
"""
import pandas as pd
from usecases import _lib as X

ID = "UC38"
WHY = "GST returns differ from books"


def detect(D, F, ctx):
    from common import inr
    G1, G3 = X.register(ctx.cid, "gstr1_summary"), X.register(ctx.cid, "gstr3b_summary")
    if G1 is None and G3 is None: return X.missing_reg(ctx, ID, "GSTR-1 / GSTR-3B summaries as filed (month, taxable, tax, ITC)", "gstr1_summary / gstr3b_summary")
    tol = float(ctx.thresholds(ID).get("tolerance_rs", 100))
    L = X.lines(D); L["m"] = L["d"].dt.strftime("%Y-%m")
    out_l = [n for n in D["lp"] if D["lp"][n] == "Duties & Taxes" and n.lower().startswith("output")]
    in_l = [n for n in D["lp"] if D["lp"][n] == "Duties & Taxes" and "input" in n.lower() and "carried" not in n.lower()]   # incl. reverse-charge input
    sal = L[L["BASETYPE"].isin(["Sales", "Credit Note"])]
    taxable = sal[sal["pg"] == "Sales Accounts"].groupby("m")["a"].sum()
    out_tax = sal[sal["ledger"].isin(out_l)].groupby("m")["a"].sum()
    setoff = set(L[L["ledger"].str.contains(r"(?i)gst payable|carried forward", regex=True)]["voucher_key"])     # monthly set-off journals are not credit taken
    itc = -L[L["ledger"].isin(in_l) & L["BASETYPE"].isin(["Purchase", "Journal", "Debit Note"]) & ~L["voucher_key"].isin(setoff)].groupby("m")["a"].sum()
    sv = X.vlive(D, "Sales"); stax = sal[sal["ledger"].isin(out_l)].groupby("voucher_key")["a"].sum()
    findings = []
    if G1 is not None:
        cm, ct, cx = X.col(G1, "month"), X.col(G1, "taxable"), X.col(G1, "tax_gstr", "tax_amount", "total_tax", "igst_cgst_sgst")
        for _, r in G1.iterrows():
            m = str(r[cm]).strip(); bt, bx = taxable.get(m, 0.0), out_tax.get(m, 0.0); rt, rx = X.num(r[ct]), X.num(r[cx])
            if abs(bx - rx) <= tol and abs(bt - rt) <= tol: continue
            gap = bx - rx
            inv = sv[(sv["d"].dt.strftime("%Y-%m") == m) & sv["voucher_key"].map(lambda k: abs(stax.get(k, 0) - gap) < 1)]
            nm = f"; invoice {inv['VOUCHERNUMBER'].iloc[0]} ({inv['PARTYLEDGERNAME'].iloc[0]}) has exactly this tax" if len(inv) else ""
            findings.append(("gstr1", m, abs(gap), f"{m}: books show output tax ₹{inr(bx)} on ₹{inr(bt)}, GSTR-1 ₹{inr(rx)} on ₹{inr(rt)} - gap ₹{inr(gap)}{nm}",
                             [m, "Books vs GSTR-1", inr(bt), inr(rt), inr(bx), inr(rx), inr(gap)], ",".join(inv["VOUCHERNUMBER"].astype(str))))
    if G3 is not None:
        cm, co, ci = X.col(G3, "month"), X.col(G3, "output"), X.col(G3, "itc")
        g1 = {str(r[X.col(G1, "month")]).strip(): X.num(r[X.col(G1, "tax_gstr", "tax_amount", "total_tax")]) for _, r in G1.iterrows()} if G1 is not None else {}
        for _, r in G3.iterrows():
            m = str(r[cm]).strip(); o3, i3 = X.num(r[co]), X.num(r[ci])
            base = g1.get(m, out_tax.get(m, 0.0))
            if o3 + tol < base:
                findings.append(("gstr3b_out", m, base - o3, f"{m}: GSTR-3B output tax ₹{inr(o3)} is ₹{inr(base - o3)} below {'GSTR-1' if m in g1 else 'the books'} (₹{inr(base)})",
                                 [m, "GSTR-3B vs GSTR-1", "", "", inr(base), inr(o3), inr(base - o3)], ""))
            bi = itc.get(m, 0.0)
            if i3 > bi + tol:
                findings.append(("gstr3b_itc", m, i3 - bi, f"{m}: input credit claimed in GSTR-3B ₹{inr(i3)} is ₹{inr(i3 - bi)} above the books (₹{inr(bi)})",
                                 [m, "GSTR-3B ITC vs books", "", "", inr(bi), inr(i3), inr(i3 - bi)], ""))
    for k, m, amt, title, row, vno in findings:
        F.add(ID, title, amt, 0.0, f"UC38.{k}", {"gstr1": "Sales in the books not reported (or reported differently) in GSTR-1",
                                                  "gstr3b_out": "Output tax short-paid in GSTR-3B - interest payable",
                                                  "gstr3b_itc": "Input credit over-claimed in GSTR-3B - reversal with interest"}[k],
              f"Books from Tally; return figures from the company's {'GSTR-1' if k == 'gstr1' else 'GSTR-3B'} summary", "Real-Tally + GST returns",
              "Correct in the next return (amendment / additional payment / reversal) with interest", f"UC38|{k}|{m}", party="GST", vouchers=vno, risk="control_violation",
              extra=f"subtype={k};rows=" + X.enc_rows([row]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "gst_return_correction", "GST return correction task", X.who(x, "tax_manager"), X.who(x, "accountant", "finance_head"),
                 ["Month", "Comparison", "Taxable (books)", "Taxable (return)", "Tax (books / basis)", "Tax (return)", "Gap ₹"], rows, f"GST return correction: {f.title.split(':')[0]}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\n{f.recommended_action}.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}", ["Corrected in the next return", "Explained - no change"],
                 "Task sent to the tax manager", 10, "Needs a person to finish (return filing)", "The next return carries the correction, or the decision is recorded")
    return A, X.checks(f), "GST returns differ from the books"
