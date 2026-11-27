"""
UC21 - Vendor bank-detail change (P2P-16). Code is needed: master changes have to be matched to the payments that followed.

Changes come from (1) the stored Tally master history (bank fields of supplier ledgers that changed between syncs) and
(2) the company's vendor master change log (evidence type vendor_change_log). A change to bank details followed by a payment
within payment_window_days is the classic diversion pattern: Critical when the change was not verified by call-back.
"""
import os
import pandas as pd
from usecases import _lib as X
from common import cdir, read_csv

ID = "UC21"
WHY = "bank details changed before a payment"
BANKW = r"(?i)bank|account|ifsc|a/c"


def _changes(D, ctx):
    out = []
    H = read_csv(cdir(ctx.cid, "history", "masters_history.csv"))
    if not H.empty and "NAME" in H and "bank_hash" in H:
        cr = X.ledgers_in(D, "Sundry Creditors")
        for n, g in H[H["NAME"].isin(cr)].groupby("NAME"):
            g = g.sort_values(g.columns[0])
            hs = g["bank_hash"].fillna("").astype(str).tolist()
            for i in range(1, len(hs)):
                if hs[i] and hs[i - 1] and hs[i] != hs[i - 1]:
                    when = pd.to_datetime(str(g.iloc[i].get("ALTEREDON") or g.iloc[i].get("extracted_at"))[:10], errors="coerce")
                    out.append({"vendor": n, "date": when, "field": "Bank details (Tally)", "old": "masked", "new": "masked", "verified": "", "source": "Tally master history"})
    R = X.register(ctx.cid, "vendor_change_log")
    if R is not None:
        cv, cd, cf = X.col(R, "vendor", "party", "supplier"), X.col(R, "date"), X.col(R, "field", "change")
        co, cn, cb, cs = X.col(R, "old"), X.col(R, "new"), X.col(R, "verified", "call_back"), X.col(R, "source")
        for _, r in R.iterrows():
            f = str(r.get(cf, ""))
            if not pd.Series([f]).str.contains(BANKW).iloc[0]: continue
            out.append({"vendor": str(r[cv]).strip(), "date": pd.to_datetime(r.get(cd, ""), errors="coerce"), "field": f, "old": str(r.get(co, "")), "new": str(r.get(cn, "")),
                        "verified": str(r.get(cb, "")), "source": "Change log" + (f" ({r.get(cs, '')})" if cs and r.get(cs, "") else "")})
    return out, R is not None


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); win = int(U.get("payment_window_days", 30))
    ch, has_log = _changes(D, ctx)
    if not ch and not has_log:
        return "Missing: vendor master change log (evidence type vendor_change_log) and no bank change in the stored Tally history yet - bank changes not checked"
    P = X.vlive(D, "Payment")
    for c in ch:
        if pd.isna(c["date"]): continue
        pp = P[(P["PARTYLEDGERNAME"] == c["vendor"]) & (P["d"] >= c["date"]) & (P["d"] <= c["date"] + pd.Timedelta(days=win))]
        ver = c["verified"].strip().lower()
        unverified = ver in ("no", "n", "false", "")
        if pp.empty and not unverified: continue
        amt = float(pp["amt"].sum()) if not pp.empty else 0.0
        sev = "critical" if (unverified and not pp.empty) else ("high" if unverified else "medium")
        title = (f"{c['vendor']}: bank details changed on {c['date'].date()} and ₹{inr(amt)} paid {int((pp['d'].min() - c['date']).days)} day(s) later"
                 if not pp.empty else f"{c['vendor']}: bank details changed on {c['date'].date()} without call-back verification")
        F.add(ID, title + (" - not verified by call-back" if unverified and not pp.empty else ""), amt, 0.0, "UC21.bank_change",
              "Bank account change before a payment - possible payment diversion",
              f"{c['field']}: {c['old']} -> {c['new']}; verified by call-back: {c['verified'] or 'not recorded'}; source {c['source']}; "
              f"{len(pp)} payment(s) within {win} days", "Real-Tally + change log", "Hold further payments; verify on the supplier's known phone number before paying",
              f"UC21|{c['vendor']}|{c['date'].date()}", party=c["vendor"], severity=sev, risk="fraud_risk", floor=0,
              vouchers=",".join(pp["VOUCHERNUMBER"].astype(str)), extra="subtype=bank;keys=" + "|".join(pp["voucher_key"].astype(str)) + ";rows=" +
              X.enc_rows([[str(c["date"].date()), c["field"], c["old"], c["new"], c["verified"] or "not recorded"]] + [[str(r.d.date()), "Payment " + str(r.VOUCHERNUMBER), "", inr(r.amt), ""] for r in pp.itertuples()]))
    return ""


def prepare(f, x):
    sub = x["sub"]; rows = X.dec_rows(sub(f, "rows")); co = x["co"]; p = f.party
    A = X.action(x, "payment_hold", "Payment hold + call-back verification", X.who(x, "accounts_payable", "finance_head"), [], ["Date", "What", "Old", "New / amount", "Verified"], rows,
                 f"URGENT: verify bank change for {p} before any further payment",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease hold further payments to {p}, call the supplier on the number we already had on file (not the one in the request) "
                 f"and confirm the new account in writing. If the change is not genuine, contact the bank immediately for the payments already made.\nRecord the result: {{RESPOND}}\n\nFinance, {co}",
                 ["Verified - genuine", "Not genuine - bank informed"], "Hold notice sent to AP and the finance head", 1,
                 "Needs a person to finish (call-back on the known number)", "The verification result is recorded")
    return A, X.checks(f), "Bank details changed shortly before a payment"
