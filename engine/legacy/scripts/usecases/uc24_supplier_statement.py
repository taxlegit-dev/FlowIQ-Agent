"""
UC24 - Supplier statement reconciliation (P2P-21). Code is needed: every line of the supplier's statement is matched to the ledger.

Statements of account (evidence type party_statements) are matched to a supplier by name (file name / evidence index party).
Statement columns: date, particulars, debit (their invoice) / credit (our payment or their credit note).
  - their invoice not in our books (invoice number read from the particulars, compared with the supplier's bill references);
  - our bill not on their statement; our debit notes not on their statement;
  - our payments after their last receipt line (in transit / not applied);
  - closing difference.
One finding per statement listing every reconciling item.
"""
import re
import pandas as pd
from usecases import _lib as X
from common import cdir, read_csv

ID = "UC24"
WHY = "supplier balance differs"


def _norm(s): return re.sub(r"[^A-Z0-9]", "", str(s).upper()).lstrip("0")


def detect(D, F, ctx):
    from common import inr
    idx = read_csv(cdir(ctx.cid, "evidence", "evidence_index.csv"))
    if idx.empty: return X.missing_reg(ctx, ID, "supplier statements of account", "party_statements")
    cr = X.ledgers_in(D, "Sundry Creditors")
    st = idx[(idx["type"] == "party_statements") & idx["party"].isin(cr) & idx["file"].str.lower().str.endswith((".csv", ".xlsx"))]
    if st.empty: return X.missing_reg(ctx, ID, "supplier statements of account (CSV / Excel)", "party_statements")
    U = ctx.thresholds(ID); tol = float(U.get("tolerance_rs", 100))
    import os
    from common import ROOT
    B = X.bills(D); tb = D["trial_balance"]
    for r in st.itertuples():
        sup = r.party; p = os.path.join(ROOT, r.file)
        S = pd.read_csv(p, dtype=str, encoding="utf-8-sig").fillna("") if p.lower().endswith(".csv") else pd.read_excel(p, dtype=str).fillna("")
        S.columns = [X._norm(c) for c in S.columns]
        cd, cp, cdr, ccr = X.col(S, "date"), X.col(S, "particulars", "description", "narration"), X.col(S, "debit"), X.col(S, "credit")
        if not (cd and cp and cdr and ccr): continue
        S["d"] = pd.to_datetime(S[cd], errors="coerce"); S["dr"] = S[cdr].map(X.num); S["crd"] = S[ccr].map(X.num)
        their_inv = {}
        for _, x in S.iterrows():
            m = re.search(r"(?:invoice|inv|bill)\s*(?:no\.?)?\s*([A-Z0-9][A-Z0-9/\-]{3,})", x[cp], re.I)
            if m and x["dr"] > 0: their_inv[_norm(m.group(1))] = (m.group(1), x["d"], x["dr"])
        ours = B[(B["ledger"] == sup) & (B["bill_type"] == "New Ref") & (B["BASETYPE"].isin(["Purchase", "Journal"]))]
        our_inv = {_norm(b.bill_name): (b.bill_name, b.d, abs(b.a)) for b in ours.itertuples()}
        st_end = S["d"].max(); rows = []
        for k, (n, d, a) in their_inv.items():
            if k not in our_inv: rows.append(["Their invoice not in our books", n, str(d.date()) if pd.notna(d) else "", inr(a)])
        for k, (n, d, a) in our_inv.items():
            if k not in their_inv and d <= st_end: rows.append(["Our bill not on their statement", n, str(d.date()), inr(a)])
        dn = X.vlive(D, "Debit Note"); dn = dn[dn["PARTYLEDGERNAME"] == sup]
        their_cr = S[S["crd"] > 0]
        for d in dn.itertuples():
            if not ((their_cr["crd"] - d.amt).abs() < 1).any() and d.d <= st_end:
                rows.append(["Our debit note not in their books", d.VOUCHERNUMBER, str(d.d.date()), inr(d.amt)])
        pv = X.vlive(D, "Payment"); pv = pv[pv["PARTYLEDGERNAME"] == sup]
        last_rcpt = their_cr["d"].max()
        for pmt in pv[pv["d"] > (last_rcpt if pd.notna(last_rcpt) else st_end)].itertuples():
            rows.append(["Our payment not in their statement (in transit)", pmt.VOUCHERNUMBER, str(pmt.d.date()), inr(pmt.amt)])
        their_bal = S["dr"].sum() - S["crd"].sum()
        our_bal = X.num(tb[tb["ledger"] == sup]["closing"].iloc[0]) if (not tb.empty and (tb["ledger"] == sup).any()) else 0.0
        diff = their_bal - our_bal
        if not rows and abs(diff) <= tol: continue
        unexpl = sum(X.num(x[3]) for x in rows if x[0].startswith("Their invoice"))
        F.add(ID, f"{sup}: statement to {st_end.date()} shows ₹{inr(their_bal)}, our books ₹{inr(our_bal)} - {len(rows)} reconciling item(s)", max(abs(diff), unexpl), 0.0,
              "UC24.statement_diff", "Supplier statement and our ledger do not agree", f"Statement {os.path.basename(r.file)}; difference ₹{inr(diff)}; "
              + "; ".join(f"{x[0]}: {x[1]} ₹{x[3]}" for x in rows[:6]), "Real-Tally + supplier statement",
              "Reconciliation query to the supplier; book genuine missing bills after GRN match", f"UC24|{sup}|{st_end.date()}", party=sup, risk="leakage", floor=0,
              extra="subtype=statement;rows=" + X.enc_rows(rows + [["Closing difference (their - ours)", "", str(st_end.date()), inr(diff)]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]; p = f.party
    A = X.action(x, "statement_reconciliation", "Statement reconciliation query", [x["party_rcpt"](x["C"], p)], X.who(x, "accounts_payable"),
                 ["Item", "Reference", "Date", "Amount ₹"], rows, f"{co}: reconciliation of your statement of account",
                 f"Dear {p},\n\nWe compared your statement with our books:\n{{TABLE}}\n\nPlease confirm the items on your side (debit note acceptance, payments received) and share copies "
                 f"of invoices we have not received.\nReply: {{RESPOND}}\n\nAccounts, {co}", ["Agreed / documents sent", "Differences explained"],
                 "Query sent to the supplier", 10, "Needs a person to finish (both sides agree the balance)", "The balance is agreed and the reconciling items are booked")
    return A, X.checks(f), "Supplier statement does not agree with the books"
