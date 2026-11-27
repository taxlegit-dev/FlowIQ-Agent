"""
UC27 - Bank reconciliation (R2R-02). Code is needed: every bank-ledger entry is matched to a statement line.

Bank statements (evidence type bank_records, CSV / Excel with date, description, debit, credit) are tied to the Tally bank ledger
whose name carries the same last 4 digits as the file name (else the only bank ledger). Matching: same direction and amount, date
within date_window_days (reference / cheque number preferred). Unmatched:
  - in books, not in bank: cheques older than stale_cheque_days = stale; other entries (duplicates, deposits not credited);
  - in bank, not in books: charges, interest, unidentified credits / debits.
Book entries after the statement end date are not compared.
"""
import os, re
import pandas as pd
from usecases import _lib as X
from common import cdir, read_csv, ROOT

ID = "UC27"
WHY = "bank and books differ"


def _load(p):
    df = pd.read_csv(p, dtype=str, encoding="utf-8-sig").fillna("") if p.lower().endswith(".csv") else pd.read_excel(p, dtype=str).fillna("")
    df.columns = [X._norm(c) for c in df.columns]
    cd, cs, cdr, ccr, cr = X.col(df, "date", "txn_date", "value_date"), X.col(df, "description", "narration", "particulars"), X.col(df, "debit", "withdrawal"), X.col(df, "credit", "deposit"), X.col(df, "ref", "cheque", "chq")
    if not (cd and cdr and ccr): return None
    out = pd.DataFrame({"d": pd.to_datetime(df[cd], errors="coerce"), "desc": df[cs] if cs else "", "ref": df[cr] if cr else "",
                        "dr": df[cdr].map(X.num), "cr": df[ccr].map(X.num)})
    return out[out["d"].notna() & ~out["desc"].str.contains("opening balance", case=False)]


def detect(D, F, ctx):
    from common import inr
    idx = read_csv(cdir(ctx.cid, "evidence", "evidence_index.csv"))
    st = idx[(idx["type"] == "bank_records") & idx["file"].str.lower().str.endswith((".csv", ".xlsx", ".xls"))] if not idx.empty else idx
    if st.empty: return X.missing_reg(ctx, ID, "bank statement (CSV / Excel: date, description, debit, credit)", "bank_records")
    U = ctx.thresholds(ID); win = int(U.get("date_window_days", 5)); stale = int(U.get("stale_cheque_days", 90))
    banks = sorted(X.ledgers_in(D, "Bank Accounts"))
    L = X.lines(D); narr = D["vouchers"].set_index("voucher_key")["NARRATION"].fillna("").astype(str); vno = D["vouchers"].set_index("voucher_key")["VOUCHERNUMBER"]
    for f in st.itertuples():
        S = _load(os.path.join(ROOT, f.file))
        if S is None or S.empty: continue
        last4 = re.findall(r"\d{4}", os.path.basename(f.file))
        bank = next((b for b in banks if any(x in b for x in last4)), banks[0] if len(banks) == 1 else None)
        if not bank: continue
        s0, s1 = S["d"].min(), S["d"].max()
        B = L[(L["ledger"] == bank) & (L["d"] >= s0 - pd.Timedelta(days=win)) & (L["d"] <= s1)].copy()
        B["amt"] = B["a"].abs(); B["dir"] = B["a"].map(lambda a: "in" if a < 0 else "out")
        S["amt"] = S["cr"].where(S["cr"] > 0, S["dr"]); S["dir"] = S["cr"].map(lambda c: "in" if c > 0 else "out")
        S["m"] = False; B["m"] = False
        for i, b in B.sort_values("d").iterrows():
            c = S[~S["m"] & (S["dir"] == b["dir"]) & ((S["amt"] - b["amt"]).abs() < 0.5) & ((S["d"] - b["d"]).abs().dt.days <= win)]
            if c.empty: continue
            j = (c["d"] - b["d"]).abs().sort_values().index[0]; S.at[j, "m"] = True; B.at[i, "m"] = True
        bo = B[~B["m"]]; so = S[~S["m"]]
        chq = r"(?i)\bch(?:q|eque)\b"
        for b in bo.itertuples():
            n = narr.get(b.voucher_key, ""); age = (s1 - b.d).days
            if re.search(chq, n) and b.dir == "out" and age > stale:
                kind, title = "stale", f"{bank}: cheque {vno.get(b.voucher_key)} of {b.d.date()} ₹{inr(b.amt)} not presented for {age} days (stale)"
            else:
                kind, title = "book_only", f"{bank}: {'receipt' if b.dir == 'in' else 'payment'} {vno.get(b.voucher_key)} of {b.d.date()} ₹{inr(b.amt)} in the books, not in the bank statement"
            F.add(ID, title, b.amt, b.amt if (kind == "book_only" and b.dir == "in") else 0.0, f"UC27.{kind}",
                  "Entry in the books with no matching bank line" + (" - cheque likely lost / not presented" if kind == "stale" else " - possible duplicate or wrong bank"),
                  f"Narration: {n[:120]}; statement {s0.date()} to {s1.date()}", "Real-Tally + bank statement",
                  "Confirm with the payee and cancel / re-issue" if kind == "stale" else "Check the entry; reverse it if it is a duplicate", f"UC27|{kind}|{b.voucher_key}",
                  party=str(b.PARTYLEDGERNAME or ""), vouchers=str(vno.get(b.voucher_key)), risk="leakage" if b.dir == "in" else "control_violation",
                  extra=f"subtype={kind};keys={b.voucher_key};rows=" + X.enc_rows([[str(b.d.date()), vno.get(b.voucher_key), n[:60], inr(b.amt), "books only"]]))
        for s in so.itertuples():
            kind = "charges" if (s.dir == "out" and re.search(r"(?i)chrg|charge|fee|commission|gst", s.desc)) else ("interest" if re.search(r"(?i)\bint", s.desc) else "bank_only")
            F.add(ID, f"{bank}: bank {'credit' if s.dir == 'in' else 'debit'} of {s.d.date()} ₹{inr(s.amt)} not in the books ({s.desc[:50]})", s.amt, 0.0, f"UC27.{kind}",
                  "Bank entry not recorded in the books", f"Statement line {s.d.date()} {s.desc}", "Bank statement",
                  "Book bank charges" if kind == "charges" else "Identify the party and book the entry", f"UC27|{kind}|{bank}|{s.d.date()}|{s.amt}",
                  party="", risk="control_violation", floor=0 if kind == "charges" else None,
                  extra=f"subtype={kind};rows=" + X.enc_rows([[str(s.d.date()), s.ref, s.desc[:60], inr(s.amt), "bank only"]]))
        F.status[f"{ID}_kpi"] = {"bank": bank, "statement": f"{s0.date()} to {s1.date()}", "matched": int(B["m"].sum()), "book_only": int(len(bo)), "bank_only": int(len(so))}
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]; k = x["sub"](f, "subtype")
    A = X.action(x, "bank_reco_item", "Bank reconciliation item", X.who(x, "accountant"), X.who(x, "finance_head"), ["Date", "Reference", "Description", "Amount ₹", "Where"], rows,
                 f"Bank reconciliation: {f.title.split(': ', 1)[-1][:80]}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\n{f.recommended_action}.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Booked / corrected in Tally", "Explained - timing difference"], "Task sent to the accountant", 3,
                 "Needs a person to finish (entry in Tally)", "The item matches in the next bank reconciliation")
    return A, X.checks(f), "Bank and books do not agree"
