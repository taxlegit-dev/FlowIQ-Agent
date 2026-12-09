"""
UC58 - Society refundable deposits (housing society). Code is needed: every permit's deposit is traced to its refund in Tally.

deposit_not_refunded       permit closed more than deposit_refund_days ago, no refund payment and no forfeiture in Tally
deposit_refunded_twice     more than one refund payment carrying the same permit number
forfeit_without_resolution deposit forfeited by journal with no committee resolution naming the permit
Data: Tally (payments / journals with the permit number in the reference or narration); registers work_permits, mc_minutes.
"""
import re
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC58"
WHY = "deposit not refunded"
LABEL = "Deposits"


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID); asof = S["asof"]
    wp = Y.need_or(ctx, F, ID, "work permits / refundable deposits register (permit, flat, closed on, deposit)", "work_permits")
    if wp is None: return ""
    ci, cf, cc, ca, cs = Y.c(wp, "permit_no", "permit", "id"), Y.c(wp, "flat", "unit"), Y.c(wp, "closed_on", "closed"), Y.c(wp, "deposit"), Y.c(wp, "deposit_status", "status")
    days = int(U.get("deposit_refund_days", 30))
    v = D["live"]; key = v["REFERENCE"].astype(str) + " " + v["NARRATION"].astype(str)
    pays = v[(v["BASETYPE"] == "Payment") & key.str.contains(r"(?i)refund")]
    forf = v[(v["BASETYPE"].isin(["Journal", "Credit Note", "Debit Note"])) & v["NARRATION"].astype(str).str.contains(r"(?i)forfeit")]
    R = Y.resolutions(ctx)
    for _, r in wp.iterrows():
        pn = str(r[ci]).strip()
        if not pn: continue
        pat = r"(?<![A-Z0-9])" + re.escape(pn) + r"(?![0-9])"
        rp = pays[(pays["REFERENCE"].astype(str) + " " + pays["NARRATION"].astype(str)).str.contains(pat)]
        ff = forf[(forf["REFERENCE"].astype(str) + " " + forf["NARRATION"].astype(str)).str.contains(pat)]
        fl = str(r[cf]); led = Y.member_of(S, fl) or ""; dep = Y.n(r[ca]) if ca else 0.0
        if len(ff):
            if R is None: Y.need(ctx, F, ID, "committee resolutions register", "mc_minutes")
            elif not Y.find_res(R, re.escape(pn)):
                x = ff.iloc[0]
                Y.add(F, ctx, ID, "forfeit_without_resolution", f"{fl}: deposit {pn} forfeited ({x['VOUCHERNUMBER']}) without a committee resolution", dep, 0.0, "Forfeiture not approved",
                      f"Journal '{str(x['NARRATION'])[:100]}'; no resolution names {pn}.", "Tally + resolutions", "Committee to ratify the forfeiture or refund the deposit", pn,
                      party=led, flat=fl, vouchers=x["VOUCHERNUMBER"], severity="medium", risk="control_violation")
            continue
        closed = Y.todate(r[cc]) if cc else pd.NaT
        if len(rp) == 0 and pd.notna(closed) and (asof - closed).days > days:
            age = (asof - closed).days
            Y.add(F, ctx, ID, "deposit_not_refunded", f"{fl}: deposit {pn} ₹{inr(dep)} not refunded {age} days after the permit closed", dep, 0.0, "Refund not processed",
                  f"Permit closed {closed.date()}; refund due within {days} days; no refund payment in Tally" + (f"; register status '{r[cs]}'" if cs else "") + ".",
                  "Work permits + Tally", "Refund the deposit (after any damage deduction approved by the committee)", pn, party=led, flat=fl,
                  severity="medium" if age > 60 else "low", risk="control_violation", cols=["Permit", "Flat", "Closed on", "Days", "Deposit ₹"], rows=[[pn, fl, str(closed.date()), age, inr(dep)]])
        if len(rp) > 1:
            Y.add(F, ctx, ID, "deposit_refunded_twice", f"{fl}: deposit {pn} refunded {len(rp)} times ({', '.join(rp['d'].dt.strftime('%d-%b'))}) - recover ₹{inr(dep * (len(rp) - 1))}",
                  dep * (len(rp) - 1), dep * (len(rp) - 1), "Refund paid twice", f"Refund payments {', '.join(rp['VOUCHERNUMBER'])} against one permit.", "Tally",
                  "Ask the member to return the second refund", pn, party=led, flat=fl, vouchers=", ".join(rp["VOUCHERNUMBER"]), severity="high", risk="leakage",
                  cols=["Payment", "Date", "Amount ₹"], rows=[[x.VOUCHERNUMBER, str(x.d.date()), inr(x.amt)] for x in rp.itertuples()])
    return ""


SPECS = {
    "deposit_not_refunded": dict(type="deposit_refund", label="Refund deposit", to="treasurer", cc=["accountant"], ask="Refund the deposit, or record the committee-approved deduction.",
                                 responses=["Refunded", "Deduction approved - balance refunded"], days=7, closure="A refund payment with the permit number is in Tally"),
    "deposit_refunded_twice": dict(type="recovery_request", label="Recover double refund", to="party", cc=["treasurer"], ask="Your interior-work deposit was refunded twice. Please return the second refund to the society's account.",
                                   responses=["Returned", "Adjusted against dues"], days=7, closure="A receipt for the amount is in Tally"),
    "forfeit_without_resolution": dict(type="waiver_ratification", label="Forfeiture needs a resolution", to="managing_committee", cc=["treasurer"], ask="Ratify the forfeiture or refund the deposit.",
                                       responses=["Ratified", "Refunded"], days=14),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["deposit_not_refunded"]), LABEL)
