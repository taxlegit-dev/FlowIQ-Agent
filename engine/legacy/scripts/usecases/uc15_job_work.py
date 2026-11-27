"""
UC15 - Job-work material tracking (P2P-08). Code is needed: every transfer to and from the job worker has to be matched.

Job workers are godowns whose name matches job_work_godown_regex (Tally practice: material sent on a stock journal / material-out
to the job worker's godown). From the stock movements:
  (a) material pending with the job worker beyond turnaround_days (FIFO by date sent); legal limit for inputs: 1 year (CGST s.143);
  (b) job-work bills (ledger matching job_work_ledger_regex) for more quantity than was returned that month (qty read from the
      bill narration: '... of 9,600 kg ...').
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC15"
WHY = "material with the job worker"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); rx = U.get("job_work_godown_regex") or r"job ?work"; tat = int(U.get("turnaround_days", 15)); tol = float(U.get("billing_tolerance_pct", 2)) / 100
    lrx = U.get("job_work_ledger_regex") or r"job ?work|machining|processing charges"
    M = X.stock_moves(D)
    if M.empty: return "0 findings: no stock movements"
    jw = sorted({g for g in M["godown"].unique() if re.search(rx, str(g), re.I)})
    if not jw: return "Not applicable: no job-worker godown in Tally (name matching the rules-sheet pattern)"
    asof = D["asof"]; rate = X.item_rate(D)
    for g in jw:
        mv = M[M["godown"] == g].sort_values("d")
        for it, h in mv.groupby("item"):
            lots = []      # matched on the challan number in the narration when both sides carry it, else first-in first-out
            for r in h.itertuples():
                ch = (re.search(r"challan\s*(?:no\.?)?\s*([A-Z0-9][A-Z0-9/\-]+)", str(r.NARRATION), re.I) or [None, ""])[1].upper()
                if r.q > 0: lots.append([r.d, r.q, r.VOUCHERNUMBER, ch])
                else:
                    q = -r.q
                    order = [l for l in lots if ch and l[3] == ch] + [l for l in lots if not (ch and l[3] == ch)]
                    for l in order:
                        if q <= 1e-6: break
                        take = min(q, l[1]); l[1] -= take; q -= take
                    lots = [l for l in lots if l[1] > 1e-6]
            for d0, q, vno, _ch in lots:
                age = (asof - d0).days
                if age <= tat or q <= 1e-6: continue
                val = q * rate.get(it, 0)
                F.add(ID, f"{g}: {q:,.0f} {it} sent on {d0.date()} not returned ({age} days)", val, 0.0, "UC15.pending",
                      "Material with the job worker beyond the agreed turnaround" + (" and beyond the 1-year limit for inputs (CGST s.143)" if age > 365 else ""),
                      f"Sent {q:,.0f} on {d0.date()} ({vno}); turnaround {tat} days (rules sheet); valued at ₹{rate.get(it, 0):,.2f}", "Real-Tally",
                      "Reconciliation request to the job worker; get the material or a written confirmation", f"UC15|pending|{g}|{it}|{d0.date()}",
                      item=it, vouchers=str(vno), risk="working_capital",
                      extra="subtype=pending;rows=" + X.enc_rows([[it, str(d0.date()), f"{q:,.0f}", age, inr(val)]]) + f";godown={g}")
        # (b) bills vs returned quantity, per month
        L = X.lines(D, "Journal", "Purchase")
        jb = L[L["ledger"].str.contains(lrx, case=False, regex=True) & (L["a"] < 0)]
        narr = D["vouchers"].set_index("voucher_key")["NARRATION"].fillna("").astype(str); vno = D["vouchers"].set_index("voucher_key")["VOUCHERNUMBER"]
        token = re.sub(r"(?i)job ?worker|[-:]", " ", g).split()
        ret = mv[mv["q"] < 0].copy(); ret["m"] = ret["d"].dt.strftime("%Y-%m")
        retm = ret.groupby("m")["q"].sum().abs().to_dict()
        for r in jb.itertuples():
            party = str(r.PARTYLEDGERNAME)
            if token and not any(t.lower() in party.lower() for t in token if len(t) > 3): continue
            m = re.search(r"([\d,]+(?:\.\d+)?)\s*(kg|nos|pcs|mt)\b", narr.get(r.voucher_key, ""), re.I)
            if not m: continue
            bq = float(m.group(1).replace(",", "")); mo = r.d.strftime("%Y-%m"); rq = retm.get(mo, 0.0)
            if bq <= rq * (1 + tol): continue
            over = bq - rq; per = -r.a / bq if bq else 0
            F.add(ID, f"{party}: billed {bq:,.0f} {m.group(2)} for {mo}; only {rq:,.0f} returned that month", over * per, over * per, "UC15.overbilled",
                  "Job-work bill for more material than was returned", f"Bill {vno.get(r.voucher_key)} ₹{inr(-r.a)} for {bq:,.0f}; returned from {g} in {mo}: {rq:,.0f}",
                  "Real-Tally", "Query to the job worker; pay only for the quantity returned", f"UC15|bill|{r.voucher_key}", party=party,
                  vouchers=str(vno.get(r.voucher_key)), risk="leakage",
                  extra=f"subtype=bill;keys={r.voucher_key};rows=" + X.enc_rows([[mo, f"{bq:,.0f}", f"{rq:,.0f}", f"{over:,.0f}", inr(over * per)]]) + f";godown={g}")
    return ""


def prepare(f, x):
    sub = x["sub"]; rows = X.dec_rows(sub(f, "rows")); co = x["co"]
    jw = f.party or sub(f, "godown").replace("Job Worker - ", "")
    pr = x["party_rcpt"](x["C"], f.party) if f.party else None
    if sub(f, "subtype") == "pending":
        cols = ["Item", "Sent on", "Quantity", "Days", "Value ₹"]
        body = f"Dear {jw},\n\nThe following material sent to you for job work is still with you as per our records:\n{{TABLE}}\n\nPlease return it or confirm the quantity with you and the expected date.\nReply: {{RESPOND}}\n\nStores, {co}"
    else:
        cols = ["Month", "Billed qty", "Returned qty", "Excess", "Excess value ₹"]
        body = f"Dear {jw},\n\nYour job-work bill is for more material than we received back:\n{{TABLE}}\n\nPlease revise the bill to the returned quantity or send the balance material.\nReply: {{RESPOND}}\n\nAccounts, {co}"
    rc = [pr] if pr and pr.get("status") == "Confirmed" else X.who(x, "warehouse")
    A = X.action(x, "jobwork_reconciliation", "Job-work reconciliation request", rc, X.who(x, "production_head", "accounts_payable"), cols, rows,
                 f"{co}: job-work material reconciliation", body, ["Material will be returned", "Bill will be revised", "Quantity not agreed"],
                 "Request sent", 7, "Needs a person to finish (job worker responds)", "The material is received back (stock journal) or the bill is revised (Tally)")
    return A, X.checks(f), "Job-work material not reconciled"
