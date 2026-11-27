"""
UC37 - Journal entry review and ledger scrutiny (R2R-14 + R2R-15). Code is needed: every manual journal and every ledger balance is
screened.

Journals (base type Journal) are scored on risk flags: SUNDAY (posted on a Sunday), REVENUE (credits a Sales / income ledger),
CASH_BANK (touches cash or bank), ROUND (a line of round_amount_rs or more in exact thousands), REVERSED (an opposite journal with the
same ledgers and amount within reversal_days), WEAK_NARRATION (blank or one word), AFTER_CLOSE (altered by a different user than
the one who entered it, when Tally records the users). A journal is reported with REVENUE or CASH_BANK, or with 2+ flags.
Routine system journals (GST set-off, depreciation, salary, interest debited by the bank) are not flagged for ROUND alone.
Ledger scrutiny: expense ledgers with a credit closing balance, income ledgers with a debit balance.
Payments are reviewed by UC4 (cash limit, duplicates) - not here.
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC37"
WHY = "journal needs review"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); rnd = float(U.get("round_amount_rs", 100000)); rev_days = int(U.get("reversal_days", 7))
    J = X.vlive(D, "Journal"); L = X.lines(D, "Journal")
    rev_led = X.ledgers_in(D, "Sales Accounts", "Direct Incomes", "Indirect Incomes"); cash = X.ledgers_in(D, "Cash-in-Hand", "Bank Accounts", "Bank OD A/c")
    by = {vk: g for vk, g in L.groupby("voucher_key")}
    sig = {vk: frozenset((r.ledger, round(r.a, 2)) for r in g.itertuples()) for vk, g in by.items()}
    for j in J.itertuples():
        g = by.get(j.voucher_key)
        if g is None: continue
        n = str(j.NARRATION or "").strip(); flags = []
        if j.d.weekday() == 6: flags.append("SUNDAY")
        if (g["ledger"].isin(rev_led) & (g["a"] > 0)).any(): flags.append("REVENUE")
        if g["ledger"].isin(cash).any(): flags.append("CASH_BANK")
        big = g[g["a"].abs() >= rnd]
        if len(big) and (big["a"].abs() % 1000 == 0).all(): flags.append("ROUND")
        if len(n.split()) <= 2: flags.append("WEAK_NARRATION")
        opp = frozenset((l, -a) for l, a in sig[j.voucher_key])
        mates = [k for k, s in sig.items() if s == opp and k != j.voucher_key]
        rv = J[J["voucher_key"].isin(mates) & ((J["d"] - j.d).abs().dt.days <= rev_days)]
        if len(rv): flags.append("REVERSED")
        if str(getattr(j, "ALTEREDBY", "") or "").strip() and str(j.ALTEREDBY) != str(getattr(j, "ENTEREDBY", "")): flags.append("ALTERED_BY_OTHER")
        if re.search(r"(?i)gst set-off|depreciation|salary|wages|interest on .* debited", n) and not ({"REVENUE", "SUNDAY", "REVERSED"} & set(flags)): continue
        if not ({"REVENUE", "CASH_BANK"} & set(flags)) and len(flags) < 2: continue
        if "REVERSED" in flags and rv["d"].min() < j.d: continue      # report the original, not its reversal
        amt = float(g[g["a"] > 0]["a"].sum())
        F.add(ID, f"Journal {j.VOUCHERNUMBER} {j.d.date()} ₹{inr(amt)}: " + ", ".join(f.lower().replace("_", " ") for f in flags) + (f" ({n[:50]})" if n else ""), amt, 0.0, "UC37." + "+".join(flags),
              "Manual journal with risk patterns", "; ".join(f"{r.ledger} {'Cr' if r.a > 0 else 'Dr'} ₹{inr(abs(r.a))}" for r in g.itertuples())
              + (f"; reversed by {', '.join(rv['VOUCHERNUMBER'])}" if len(rv) else ""), "Real-Tally", "Finance head to review the support and approval",
              f"UC37|{j.voucher_key}", party=str(j.PARTYLEDGERNAME or ""), vouchers=str(j.VOUCHERNUMBER) + ("," + ",".join(rv["VOUCHERNUMBER"]) if len(rv) else ""),
              risk="fraud_risk" if "REVENUE" in flags or "CASH_BANK" in flags else "control_violation",
              extra=f"subtype=journal;keys={j.voucher_key};flags={'+'.join(flags)};rows=" + X.enc_rows([[r.ledger, "Cr" if r.a > 0 else "Dr", inr(abs(r.a))] for r in g.itertuples()]))
    tb = D["trial_balance"]
    if not tb.empty:
        for r in tb.itertuples():
            c = X.num(r.closing); pg = r.primary_group
            if pg in ("Direct Expenses", "Indirect Expenses") and c > 1 and not re.search(r"(?i)round off|discount", r.ledger):
                kind = "expense ledger with a credit balance"
            elif pg in ("Sales Accounts", "Direct Incomes", "Indirect Incomes") and c < -1 and not re.search(r"(?i)return", r.ledger):
                kind = "income ledger with a debit balance"
            else: continue
            F.add(ID, f"{r.ledger}: {kind} ₹{inr(abs(c))}", abs(c), 0.0, "UC37.wrong_nature", "Ledger balance of the wrong nature - wrong posting or reclassification error",
                  f"Closing {'Cr' if c > 0 else 'Dr'} ₹{inr(abs(c))} on {D['asof'].date()}", "Real-Tally", "Scrutinise the ledger and correct the posting", f"UC37|nature|{r.ledger}",
                  risk="control_violation", floor=0, extra="subtype=ledger;rows=" + X.enc_rows([[r.ledger, "Cr" if c > 0 else "Dr", inr(abs(c))]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "journal_review", "Journal / ledger review (internal)", X.who(x, "finance_head"), X.who(x, "accountant"), ["Ledger", "Dr / Cr", "Amount ₹"], rows,
                 f"Review: {f.title.split(':')[0][:80]}", f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease check the supporting document and who approved it; reverse or correct it if it is not supported.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Supported - approved", "Corrected / reversed"], "Sent to the finance head", 5,
                 "Needs a person to finish (finance head reviews)", "The decision is recorded")
    return A, X.checks(f), "Journal / ledger needs review"
