"""
UC66 - Flipkart marketplace reconciliation (Tally vs Flipkart Seller Hub). Code is needed: every month's orders, returns and
payouts are matched to the books.

Flipkart data: the Flipkart connector's files (Flipkart_Orders_*, Flipkart_Returns_*, Flipkart_Payments_*) or the same Seller Hub
downloads dropped in a folder, in companies/<id>/evidence/flipkart/ (evidence type flipkart_reports). Tally: the party ledgers
that are Flipkart (config/connectors.yaml > flipkart > signals > party_regex, or thresholds party_regex).

sales_gap     month by month: value of orders shipped / delivered (cancelled left out) vs sales booked to Flipkart in Tally
returns_gap   returns received in the month vs credit notes booked to Flipkart
payout_unbooked / receipt_unmatched   each payout (by UTR, else amount and date within payout_window_days) vs receipts from Flipkart
A file that is not there makes its check Missing - nothing is assumed.
"""
import glob, os, re
import pandas as pd
from usecases import _lib as X
from common import cdir, inr, load_yaml

ID = "UC66"
WHY = "Flipkart and books differ"


def _read(cid, pat):
    base = cdir(cid, "evidence", "flipkart")
    fs = [p for p in glob.glob(os.path.join(base, "**", "*"), recursive=True) if os.path.isfile(p) and re.search(pat, os.path.basename(p), re.I)
          and p.lower().endswith((".csv", ".xlsx", ".xls", ".txt"))]
    out = []
    for p in sorted(fs):
        try:
            df = pd.read_excel(p, dtype=str) if p.lower().endswith((".xlsx", ".xls")) else pd.read_csv(p, dtype=str, sep="\t" if p.lower().endswith(".txt") else ",", encoding="utf-8-sig")
        except Exception:
            continue
        df.columns = [X._norm(c) for c in df.columns]; df["_file"] = os.path.basename(p); out.append(df.fillna(""))
    if not out: return None
    df = pd.concat(out, ignore_index=True)
    key = X.col(df, "order_item_id", "return_id")
    if key and (df[key].astype(str).str.strip() != "").all():          # overlapping fetches: one row per order item / return
        return df.drop_duplicates(subset=[key], keep="last")
    return df.drop_duplicates(subset=[c for c in df.columns if c != "_file"])


def _month(s):
    d = pd.to_datetime(s, errors="coerce", dayfirst=not str(s)[:4].isdigit())
    return d.strftime("%Y-%m") if pd.notna(d) else ""


def detect(D, F, ctx):
    U = ctx.thresholds(ID)
    rx = U.get("party_regex") or (((load_yaml("connectors.yaml") or {}).get("connectors", {}).get("flipkart") or {}).get("signals") or {}).get("party_regex", r"(?i)flipkart")
    parties = {l for l, g in D["lp"].items() if re.search(rx, l) and g in ("Sundry Debtors", "Sundry Creditors")}
    if not parties: return "Not applicable: no Flipkart party ledger in Tally"
    tol, mn, win = float(U.get("tolerance_pct", 2)) / 100, float(U.get("min_finding_rs", 1000)), int(U.get("payout_window_days", 5))
    L = D["L_live"]; asof = pd.Timestamp(D["asof"])
    PL = L[L["ledger"].isin(parties)]
    book = lambda base: (-PL[PL["BASETYPE"] == base]["a"]).groupby(PL["d"].dt.strftime("%Y-%m")).sum() if base == "Sales" else \
        (PL[PL["BASETYPE"] == base]["a"]).groupby(PL["d"].dt.strftime("%Y-%m")).sum()
    miss = []
    o = _read(ctx.cid, r"order|shipment|sales")
    if o is None: miss.append("Flipkart orders report")
    else:
        cd, cs, ca = X.col(o, "dispatch_date", "shipped_on", "order_date", "invoice_date"), X.col(o, "status", "order_status"), X.col(o, "invoice_amount", "total_price", "amount", "selling_price")
        if cd and ca:
            o = o[~o[cs].astype(str).str.contains(r"(?i)cancel", regex=True)] if cs else o
            fk = o[ca].map(X.num).groupby(o[cd].map(_month)).sum()
            bk = book("Sales"); rows = []; gap_t = 0.0
            for m in sorted(m for m in fk.index if m and m <= asof.strftime("%Y-%m")):
                f_, b_ = float(fk.get(m, 0)), float(bk.get(m, 0)); g = f_ - b_
                rows.append([m, inr(f_), inr(b_), inr(g)])
                if abs(g) > max(mn, tol * f_): gap_t += g
            if abs(gap_t) > mn:
                F.add(ID, f"Flipkart: orders ₹{inr(abs(gap_t))} {'more' if gap_t > 0 else 'less'} than the sales booked to Flipkart in Tally", abs(gap_t), abs(gap_t) if gap_t > 0 else 0.0,
                      "UC66.sales_gap", "Orders not invoiced in Tally (or booked in another month / to another party)" if gap_t > 0 else "Sales booked to Flipkart that Flipkart does not show",
                      "; ".join(f"{r[0]} Flipkart ₹{r[1]} vs Tally ₹{r[2]}" for r in rows[-4:]), "Real-Tally + Flipkart", "Book the missing sales invoices / correct the month",
                      "UC66|sales", party=sorted(parties)[0], risk="leakage", extra="subtype=sales_gap;rows=" + X.enc_rows(rows))
    r = _read(ctx.cid, r"return")
    if r is None: miss.append("Flipkart returns report")
    else:
        cd, ca, cs = X.col(r, "return_date", "received_date", "created_date", "date"), X.col(r, "amount", "refund_amount", "return_amount", "invoice_amount"), X.col(r, "status")
        if cd and ca:
            r = r[~r[cs].astype(str).str.contains(r"(?i)cancel|rejected", regex=True)] if cs else r
            fk = r[ca].map(X.num).groupby(r[cd].map(_month)).sum(); bk = book("Credit Note"); rows = []; gap_t = 0.0
            for m in sorted(m for m in fk.index if m and m <= asof.strftime("%Y-%m")):
                f_, b_ = float(fk.get(m, 0)), float(bk.get(m, 0)); g = f_ - b_
                rows.append([m, inr(f_), inr(b_), inr(g)])
                if g > max(mn, tol * f_): gap_t += g
            if gap_t > mn:
                F.add(ID, f"Flipkart: returns ₹{inr(gap_t)} with no credit note in Tally", gap_t, 0.0, "UC66.returns_gap", "Returns received but not reversed in the books - sales and GST overstated",
                      "; ".join(f"{x[0]} returns ₹{x[1]} vs credit notes ₹{x[2]}" for x in rows[-4:]), "Real-Tally + Flipkart", "Book credit notes for the returns", "UC66|returns",
                      party=sorted(parties)[0], risk="control_violation", extra="subtype=returns_gap;rows=" + X.enc_rows(rows))
    p = _read(ctx.cid, r"payment|settlement|payout")
    if p is None: miss.append("Flipkart payments (settlement) report")
    else:
        cd, ca, cu = X.col(p, "settlement_date", "payment_date", "date"), X.col(p, "bank_settlement_value", "settlement_amount", "amount", "net_amount"), X.col(p, "utr", "neft_id", "settlement_ref", "reference")
        if cd and ca:
            P = pd.DataFrame({"d": pd.to_datetime(p[cd], errors="coerce"), "a": p[ca].map(X.num), "u": p[cu].astype(str).str.strip() if cu else ""}).groupby(["u", "d"], as_index=False)["a"].sum()
            V = D["vouchers"].drop_duplicates("voucher_key").set_index("voucher_key")
            R_ = PL[(PL["BASETYPE"] == "Receipt") & (PL["a"] > 0)].copy()
            R_["txt"] = R_["voucher_key"].map(lambda k: f"{V.at[k, 'REFERENCE']} {V.at[k, 'NARRATION']}" if k in V.index else ""); R_["m"] = False
            for x in P[P["a"] > 0].itertuples():
                c = R_[~R_["m"] & (R_["txt"].str.contains(re.escape(x.u)) if x.u and x.u != "nan" else False)]
                if c.empty: c = R_[~R_["m"] & ((R_["a"] - x.a).abs() < 1) & ((R_["d"] - x.d).abs().dt.days <= win)]
                if len(c): R_.at[c.index[0], "m"] = True; continue
                if x.a < mn: continue
                F.add(ID, f"Flipkart payout ₹{inr(x.a)} of {x.d.date() if pd.notna(x.d) else ''} not found as a receipt in Tally", x.a, x.a, "UC66.payout_unbooked",
                      "Payout received in the bank but not booked, or booked to another ledger", f"Payout ref {x.u}; no receipt from Flipkart with this reference or amount within {win} days",
                      "Flipkart payments + Tally", "Book the receipt against the Flipkart ledger", f"UC66|payout|{x.u}|{x.a}", party=sorted(parties)[0], risk="leakage",
                      extra="subtype=payout_unbooked;rows=" + X.enc_rows([[str(x.d.date()) if pd.notna(x.d) else "", x.u, inr(x.a)]]))
            for x in R_[~R_["m"] & (R_["d"] >= P["d"].min()) & (R_["d"] <= P["d"].max())].itertuples():
                if x.a < mn: continue
                F.add(ID, f"Receipt ₹{inr(x.a)} booked from Flipkart on {x.d.date()} is not in Flipkart's payouts", x.a, 0.0, "UC66.receipt_unmatched",
                      "Receipt booked to Flipkart that is not a Flipkart payout (another party, or entered twice)", f"Narration: {x.txt[:120]}", "Real-Tally + Flipkart payments",
                      "Check the bank entry and correct the party", f"UC66|rcpt|{x.voucher_key}", party=x.ledger, risk="control_violation",
                      extra="subtype=receipt_unmatched;rows=" + X.enc_rows([[str(x.d.date()), x.txt[:40], inr(x.a)]]))
    if miss:
        F.status[f"{ID}_missing"] = {"count": len(miss), "what": "Flipkart reports", "detail": "Missing: " + "; ".join(miss) + " - connect Flipkart in Connections, or add the Seller Hub downloads to a folder"}
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]; k = x["sub"](f, "subtype")
    cols = {"sales_gap": ["Month", "Flipkart ₹", "Tally ₹", "Difference ₹"], "returns_gap": ["Month", "Returns ₹", "Credit notes ₹", "Difference ₹"]}.get(k, ["Date", "Reference", "Amount ₹"])
    A = X.action(x, "marketplace_books", "Flipkart reconciliation item", X.who(x, "accountant"), X.who(x, "finance_head"), cols, rows,
                 f"Flipkart vs books: {f.title[:90]}", f"Hi,\n\n{f.title}.\n{{TABLE}}\n\n{f.recommended_action}.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Corrected in Tally", "Explained - timing / other ledger"], "Task sent to the accountant", 5, "Needs a person to finish (entry in Tally)",
                 "The difference is gone in the next Flipkart reconciliation")
    return A, X.checks(f), WHY
