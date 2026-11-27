"""
UC33 - Period-end cut-off: accruals, provisions and prepaids (R2R-09 + R2R-10). Code is needed: every recurring expense and
every annual payment has to be traced across the months.

  (a) recurring expense missing: a ledger + party booked in at least recurring_min_months of the last 6 months; the service month is
      read from the narration ('rent for Sep 2026'), else the voucher month. Months up to the as-of month not covered need an accrual
      (amount = average of the last three bookings - shown as a proposal, labelled as such);
  (b) goods received not billed: receipt notes with no purchase bill at the as-of date (value at PO rate) - accrue;
  (c) prepaid: an expense of at least prepaid_min_rs whose narration states a period running beyond the as-of date
      ('1-Jul-2026 to 30-Jun-2027'); prepaid = amount x days after the as-of date / days in the period.
Journal proposals (Dr expense / Cr provision; Dr prepaid / Cr expense) are posted only after approval.
"""
import pandas as pd
from usecases import _lib as X

ID = "UC33"
WHY = "period-end cut-off"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); rmin = int(U.get("recurring_min_months", 4)); pmin = float(U.get("prepaid_min_rs", 50000))
    asof = D["asof"]; am = asof.strftime("%Y-%m")
    L = X.lines(D, "Journal", "Purchase", "Payment"); vv = D["vouchers"].set_index("voucher_key")
    E = L[L["pg"].isin(["Direct Expenses", "Indirect Expenses"]) & (L["a"] < 0)].copy()
    E["narr"] = E["voucher_key"].map(vv["NARRATION"]).fillna("").astype(str)
    E["svc"] = E.apply(lambda r: (X.months_in_text(r["narr"]) or [r["d"].strftime("%Y-%m")])[-1], axis=1)
    E["party"] = E["PARTYLEDGERNAME"].fillna("").astype(str)
    last6 = {(asof - pd.DateOffset(months=i)).strftime("%Y-%m") for i in range(0, 7)}
    for (led, party), g in E.groupby(["ledger", "party"]):
        sm = sorted(set(g["svc"]) & last6)
        if len(sm) < rmin or not party: continue
        latest = max(g["svc"])
        if latest >= am: continue
        miss = []
        p = pd.Period(latest, "M") + 1
        while str(p) <= am: miss.append(str(p)); p += 1
        avg = float((-g.sort_values("d")["a"]).tail(3).mean())
        amt = avg * len(miss)
        F.add(ID, f"{led} ({party}): not booked for {', '.join(miss)} - accrue about ₹{inr(amt)}", amt, 0.0, "UC33.recurring_missing",
              "Recurring expense missing for the period (cut-off)", f"Booked for {len(sm)} of the last 6 months (latest service month {latest}); average of the last three ₹{inr(avg)}",
              "Real-Tally (amount = average, a proposal)", "Accrual journal for approval (Dr expense, Cr provision for expenses)", f"UC33|rec|{led}|{party}|{am}",
              party=party, risk="control_violation", extra="subtype=accrual;impact_basis=proposal - average of the last three;rows=" +
              X.enc_rows([[led, "Provision for Expenses", ", ".join(miss), inr(amt), "average of the last three bookings"]]))
    # (b) receipt notes not billed
    grn = X.items(D, "Receipt Note"); bills = X.items(D, "Purchase")
    billed = set(bills.loc[bills["tracking_no"] != "", "tracking_no"])
    un = grn[~grn["VOUCHERNUMBER"].isin(billed)]
    if not un.empty:
        rows = [[r.VOUCHERNUMBER, str(r.d.date()), r.PARTYLEDGERNAME, r.item, inr(abs(r.amount))] for r in un.itertuples()]
        tot = float(un["amount"].abs().sum())
        F.add(ID, f"Goods received not billed at {asof.date()}: {un['VOUCHERNUMBER'].nunique()} receipt note(s) ₹{inr(tot)} - accrue the liability", tot, 0.0, "UC33.grn_accrual",
              "Purchases received but not booked - cost and liability understated", "Receipt notes with no purchase bill carrying them (value at PO rate, before GST)",
              "Real-Tally", "Accrual journal for approval (Dr purchases, Cr GRN-not-billed provision); reverse when the bill is booked", f"UC33|grn|{am}",
              party="Suppliers", risk="control_violation", extra="subtype=grn;rows=" + X.enc_rows(rows))
    # (c) prepaid
    for r in E[(-E["a"]) >= pmin].itertuples():
        rg = X.date_range_in_text(r.narr)
        if not rg: continue
        a, b = rg
        if b <= asof: continue
        tot_days = (b - a).days + 1; left = (b - max(asof, a - pd.Timedelta(days=1))).days
        pre = -r.a * left / tot_days
        F.add(ID, f"{r.ledger}: ₹{inr(-r.a)} for {a.date()} to {b.date()} charged in full - ₹{inr(pre)} relates to the period after {asof.date()}", pre, pre, "UC33.prepaid",
              "Annual payment charged fully to the month it was paid - expense overstated, prepaid asset missing", f"Voucher {vv['VOUCHERNUMBER'].get(r.voucher_key)}; narration: {r.narr[:100]}",
              "Real-Tally", "Prepaid adjustment journal for approval (Dr prepaid expenses, Cr expense); release monthly", f"UC33|pre|{r.voucher_key}|{r.ledger}",
              party=r.party, vouchers=str(vv["VOUCHERNUMBER"].get(r.voucher_key)), risk="control_violation",
              extra=f"subtype=prepaid;keys={r.voucher_key};rows=" + X.enc_rows([["Prepaid Expenses", r.ledger, f"{left} of {tot_days} days", inr(pre), f"{a.date()} to {b.date()}"]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]; k = x["sub"](f, "subtype")
    cols = ["Debit", "Credit", "Period", "Amount ₹", "Basis"] if k != "grn" else ["Receipt note", "Date", "Supplier", "Item", "Value ₹"]
    A = X.action(x, "accrual_journal", "Month-end journal proposal (for approval)", X.who(x, "accountant"), X.who(x, "finance_head"), cols, rows,
                 f"Month-end cut-off: {f.title.split(':')[0][:70]}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease confirm the amount (bill / agreement) and post the journal after the finance head approves; reverse accruals when the bill is booked.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Journal posted", "Not needed - reason recorded"], "Proposal sent to the accountant", 3,
                 "Needs a person to finish (accountant posts the journal)", "The journal is found in Tally, or the decision is recorded")
    return A, X.checks(f), "Period-end cut-off adjustment needed"
