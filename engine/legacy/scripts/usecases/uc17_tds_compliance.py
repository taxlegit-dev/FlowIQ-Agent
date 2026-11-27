"""
UC17 - TDS compliance: deduction, deposit and return (P2P-12 + R2R-17). Code is needed: every expense and purchase bill is tested
against the deduction rules, and the TDS ledgers are tied to deposits and returns month by month.

(a) Deduction. Nature of payment from the expense ledger (rules sheet patterns, default below) and the payee's PAN type.
    Rates / thresholds (Income-tax Act, 2025 s.393 for amounts on or after 1-Apr-2026; same values under the 1961 Act for FY 2025-26):
      contractor   1% (individual / HUF) or 2% - single bill above ₹30,000 or year total above ₹1,00,000
      professional 10% - year total above ₹50,000          rent (land / building) 10% - rent above ₹50,000 a month
      rent (plant) 2% - rent above ₹50,000 a month           commission 2% - year total above ₹20,000
      purchase of goods 0.1% of the purchases above ₹50 lakh from one seller in the year (buyer's turnover above ₹10 crore)
    Expected TDS vs TDS credited in the same voucher; short deduction per payee and nature.
(b) Deposit. Liability (credits to TDS ledgers) per month vs deposits (payments to TDS ledgers); due on the 7th of the next month.
(c) Return. TDS per the quarterly return summary (evidence type tds_return) vs the books, per ledger and month.
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC17"
WHY = "TDS short / late"
NATURE_DEFAULT = [("rent_plant", r"(?i)hire.*(plant|machine|equipment)|(plant|machine|equipment).*(rent|hire)"), ("rent_building", r"(?i)\brent\b"),
                  ("professional", r"(?i)professional|legal|audit fee|consult|technical fee|advocate"), ("commission", r"(?i)commission|brokerage"),
                  ("contractor", r"(?i)job ?work|machining|contract|security|freight|cartage|transport|canteen|catering|housekeeping|labour|manpower")]
RULE = {"contractor": (None, 30000, 100000), "professional": (10, None, 50000), "rent_building": (10, "month", 50000), "rent_plant": (2, "month", 50000),
        "commission": (2, None, 20000)}


def _rate_contractor(pan): return 1 if (len(pan) == 10 and pan[3] in "PH") else 2


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); tol = float(U.get("tolerance_rs", 100)); dd = int(U.get("deposit_due_day", 7))
    lower = {x.strip() for x in str(U.get("lower_deduction_parties") or "").split("|") if x.strip()}
    nat = U.get("nature_patterns") or NATURE_DEFAULT
    L = X.lines(D, "Journal", "Purchase", "Payment"); info = X.party_info(D); cr = X.ledgers_in(D, "Sundry Creditors")
    tdsl = {n for n in D["lp"] if re.search(r"(?i)\bTDS\b", n) and D["lp"][n] in ("Duties & Taxes", "Current Liabilities") and not re.search(r"(?i)receivable", n)}
    if not tdsl: return "Missing: no TDS payable ledger in Tally - deduction cannot be checked"
    tds_v = L[L["ledger"].isin(tdsl) & (L["a"] > 0)].groupby("voucher_key")["a"].sum()
    exp = L[L["pg"].isin(["Direct Expenses", "Indirect Expenses"]) & (L["a"] < 0) & L["PARTYLEDGERNAME"].isin(cr)].copy()
    exp["nature"] = exp["ledger"].map(lambda l: next((k for k, rx in nat if re.search(rx, l)), ""))
    exp = exp[exp["nature"] != ""]; exp["amt"] = -exp["a"]
    fy0 = pd.Timestamp(year=D["asof"].year if D["asof"].month >= 4 else D["asof"].year - 1, month=4, day=1)
    exp = exp[exp["d"] >= fy0]
    for (party, n), g in exp.sort_values("d").groupby(["PARTYLEDGERNAME", "nature"]):
        if party in lower: continue
        pan = str(info.loc[party].get("INCOMETAXNUMBER") or "") if party in info.index else ""
        pan = pan if re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", pan) else (str(info.loc[party].get("PARTYGSTIN") or "")[2:12] if party in info.index else "")
        rate, single, agg = RULE[n]
        if n == "contractor": rate = _rate_contractor(pan)
        cum, rows, short = 0.0, [], 0.0
        for r in g.itertuples():
            cum += r.amt
            if RULE[n][1] == "month": due_ = r.amt > agg
            elif n == "contractor": due_ = r.amt > single or cum > agg
            else: due_ = cum > agg
            exp_t = round(r.amt * rate / 100) if due_ else 0
            if due_ and n not in ("contractor",) and RULE[n][1] != "month" and cum - r.amt <= agg:   # first bill crossing the year limit: TDS on the whole year
                exp_t = round(cum * rate / 100) - sum(int(x[4]) for x in rows)
            act = float(tds_v.get(r.voucher_key, 0.0))
            s = exp_t - act
            rows.append([str(r.d.date()), D["vouchers"].set_index("voucher_key")["VOUCHERNUMBER"].get(r.voucher_key, ""), inr(r.amt), f"{rate}%", exp_t, round(act), round(s)])
            if s > tol: short += s
        if short <= tol: continue
        ref = X.tds_ref(n, g["d"].max())
        F.add(ID, f"{party}: TDS short-deducted ₹{inr(short)} on {n.replace('_', ' ')} ({rate}%, {ref.split(' (')[0]})", short, 0.0, "UC17.short_deduction",
              "Tax not deducted / deducted at a lower rate - interest, and the expense is disallowed until deposited",
              f"{len(g)} bill(s) ₹{inr(g['amt'].sum())} this year; {ref}; payee PAN {'type ' + pan[3] if pan else 'not in Tally'}", "Real-Tally",
              "Deduct the shortfall from the next payment, deposit with interest and revise the return", f"UC17|ded|{party}|{n}", party=party, risk="control_violation",
              severity="high" if short >= 25000 else "medium", floor=float(U.get("min_short_rs", 1000)),
              extra=f"subtype=deduction;nature={n};rows=" + X.enc_rows([x for x in rows if x[6] > tol][-12:]))
    # purchase of goods (0.1% above ₹50 lakh per seller)
    if U.get("buyer_turnover_above_10cr", True):
        P = X.lines(D, "Purchase"); P = P[P["pg"] == "Purchase Accounts"].copy(); P["amt"] = -P["a"]
        party_of = D["vouchers"].set_index("voucher_key")["PARTYLEDGERNAME"]; P["party"] = P["voucher_key"].map(party_of)
        P = P[P["d"] >= fy0]
        for party, g in P.sort_values("d").groupby("party"):
            tot = g["amt"].sum()
            if tot <= 5000000 or party in lower: continue
            ded = g["voucher_key"].map(tds_v).fillna(0).sum()
            exp_t = round((tot - 5000000) * 0.001); s = exp_t - ded
            if s <= tol: continue
            cross = g[g["amt"].cumsum() > 5000000]["d"].min()
            F.add(ID, f"{party}: TDS on purchase of goods not deducted - ₹{inr(s)} (purchases ₹{inr(tot)} crossed ₹50 lakh on {cross.date()})", s, 0.0, "UC17.purchase_goods",
                  "TDS at 0.1% on purchases above ₹50 lakh from one seller not deducted", f"Purchases (before GST) ₹{inr(tot)}; TDS due ₹{inr(exp_t)}; deducted ₹{inr(ded)}; {X.tds_ref('purchase_goods', cross)}",
                  "Real-Tally", "Deduct on further bills; deposit the shortfall with interest", f"UC17|194q|{party}", party=party, risk="control_violation", floor=float(U.get("min_short_rs", 1000)),
                  extra="subtype=purchase;rows=" + X.enc_rows([[str(cross.date()), "purchases above ₹50 lakh", inr(tot - 5000000), "0.1%", exp_t, round(ded), round(s)]]))
    # (b) deposit: the liability of month m is deposited in month m+1 (due on the 7th; March by 30 April)
    T = L[L["ledger"].isin(tdsl)].copy()
    liab = T[(T["a"] > 0) & (T["BASETYPE"] != "Payment")].groupby(T["d"].dt.strftime("%Y-%m"))["a"].sum()
    mon = T[(T["a"] > 0) & (T["BASETYPE"] != "Payment")].groupby([T["d"].dt.strftime("%Y-%m"), "ledger"])["a"].sum()
    dep = T[(T["a"] < 0) & (T["BASETYPE"] == "Payment")].copy(); dep["m"] = dep["d"].dt.strftime("%Y-%m")
    rows_late, rows_short = [], []
    for m, v in liab.sort_index().items():
        y, mo = int(m[:4]), int(m[5:]); nm = f"{y + (mo == 12)}-{mo % 12 + 1:02d}"
        due = pd.Timestamp(year=y, month=4, day=30) if mo == 3 else pd.Timestamp(year=y + (mo == 12), month=mo % 12 + 1, day=dd)
        if due > D["asof"]: continue
        dm = dep[dep["m"] == nm]; paid = -dm["a"].sum()
        if paid + tol < v:
            rows_short.append([m, inr(v), str(due.date()), str(dm["d"].max().date()) if len(dm) else "not paid", inr(paid), inr(v - paid)])
        late = dm[dm["d"] > due]
        if len(late):
            rows_late.append([m, inr(v), str(due.date()), str(late["d"].max().date()), (late["d"].max() - due).days, inr(-late["a"].sum())])
    if rows_late:
        F.add(ID, f"TDS deposited late for {len(rows_late)} month(s): " + ", ".join(r[0] for r in rows_late), 0.0, 0.0, "UC17.late_deposit",
              "TDS paid after the due date - interest at 1.5% a month or part of a month", "; ".join(f"{r[0]}: due {r[2]}, paid {r[3]} ({r[4]} days late)" for r in rows_late),
              "Real-Tally", "Pay interest; deposit by the due date - due-date alert", "UC17|late", party="Statutory", risk="control_violation", severity="medium", floor=0,
              extra="subtype=deposit;rows=" + X.enc_rows(rows_late))
    if rows_short:
        amt = sum(X.num(r[5]) for r in rows_short)
        F.add(ID, f"TDS deposited short: ₹{inr(amt)} for " + ", ".join(r[0] for r in rows_short), amt, 0.0, "UC17.short_deposit",
              "TDS deducted but not fully deposited - interest and penalty exposure", "; ".join(f"{r[0]}: liability ₹{r[1]}, deposited ₹{r[4]}" for r in rows_short), "Real-Tally",
              "Deposit the balance with interest", "UC17|short", party="Statutory", risk="control_violation", severity="high",
              extra="subtype=deposit;rows=" + X.enc_rows(rows_short))
    # (c) return vs books
    R = X.register(ctx.cid, "tds_return")
    if R is None:
        F.status[f"{ID}_review"] = "Missing: TDS return summary (evidence type tds_return) - return vs books not checked"
    else:
        cl, cm, ct = X.col(R, "ledger"), X.col(R, "month"), X.col(R, "tds_per_return", "tds", "amount")
        rows = []
        for _, r in R.iterrows():
            bk = mon.get((str(r[cm]).strip(), str(r[cl]).strip()), 0.0); rt = X.num(r[ct])
            if abs(bk - rt) > tol: rows.append([str(r[cm]), str(r[cl]), inr(bk), inr(rt), inr(bk - rt)])
        if rows:
            amt = sum(abs(X.num(x[4])) for x in rows)
            F.add(ID, f"TDS return differs from the books: {len(rows)} line(s), ₹{inr(amt)}", amt, 0.0, "UC17.return_mismatch",
                  "Deductions in the books not reported (or reported wrongly) in the TDS return - payees lose credit, notices follow",
                  "; ".join(f"{x[0]} {x[1]}: books ₹{x[2]} vs return ₹{x[3]}" for x in rows), "Real-Tally + TDS return", "File a correction statement",
                  "UC17|return", party="Statutory", risk="control_violation", floor=float(U.get("min_short_rs", 1000)), extra="subtype=return;rows=" + X.enc_rows(rows))
    return ""


def prepare(f, x):
    sub = x["sub"]; rows = X.dec_rows(sub(f, "rows")); co = x["co"]; st = sub(f, "subtype")
    cols = {"deduction": ["Date", "Voucher", "Amount ₹", "Rate", "TDS due ₹", "TDS deducted ₹", "Short ₹"], "purchase": ["From", "Basis", "Above limit ₹", "Rate", "TDS due ₹", "Deducted ₹", "Short ₹"],
            "deposit": ["Month", "Liability ₹", "Due date", "Paid on", "Days late / deposited ₹", "Amount ₹"], "return": ["Month", "Ledger", "Books ₹", "Return ₹", "Difference ₹"]}[st]
    A = X.action(x, "tds_correction", "TDS correction task", X.who(x, "tax_manager", "accountant"), X.who(x, "finance_head"), cols, rows,
                 f"TDS: {f.title.split(' - ')[0][:90]}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\n{f.recommended_action}. Section reference: as shown in the finding (Income-tax Act, 2025 for amounts from 1-Apr-2026).\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Corrected / deposited", "Not applicable - reason recorded"], "Task sent to tax and accounts", 5,
                 "Needs a person to finish (deposit / correction statement)", "A TDS entry / challan for the shortfall is found in Tally, or the decision is recorded")
    return A, X.checks(f), "TDS not deducted / deposited / reported correctly"
