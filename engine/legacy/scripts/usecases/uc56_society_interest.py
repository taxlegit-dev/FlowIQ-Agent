"""
UC56 - Society interest on arrears and waivers (housing society). Code is needed: the bye-law interest is recomputed bill by
bill from the member's own payment history.

interest_not_levied        at each bill: principal overdue more than interest_after_days x interest_rate_pct_pa / 12, compared
                           with the interest the bill carried (bills and payments from the resident app; opening dues from Tally)
waiver_without_resolution  credit note / journal to a member ledger that says 'waiver', with no committee resolution recorded for
                           that flat (higher severity when the flat belongs to a committee member)
Data: Tally; registers society_bills, society_payments, mc_minutes, committee_members.
"""
import re
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC56"
WHY = "interest not charged / waiver"
LABEL = "Interest and waivers"


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID)
    if not S["members"]: return "Not applicable: no member ledgers (Sundry Debtors) in Tally"
    rate = float(U.get("interest_rate_pct_pa", 18)) / 100; after = int(U.get("interest_after_days", 30))
    bills = Y.need_or(ctx, F, ID, "member bills register (bill no, date, due date, flat, interest, bill amount)", "society_bills")
    pays = Y.need_or(ctx, F, ID, "resident app / ERP payments report", "society_payments")
    if bills is not None and pays is not None:
        cb, cbd, cdd, cf, ci, ca = (Y.c(bills, "bill_no", "bill"), Y.c(bills, "bill_date", "date"), Y.c(bills, "due_date"), Y.c(bills, "flat", "unit"),
                                    Y.c(bills, "interest"), Y.c(bills, "bill_amount", "amount", "total"))
        cr = Y.c(bills, "interest_rule")
        B = pd.DataFrame({"no": bills[cb], "d": bills[cbd].map(Y.todate), "due": bills[cdd].map(Y.todate), "flat": bills[cf].astype(str),
                          "int": bills[ci].map(Y.n) if ci else 0.0, "amt": bills[ca].map(Y.n), "rule": bills[cr].astype(str) if cr else ""}).dropna(subset=["d"])
        pd_, pf, pa, ps = Y.c(pays, "date"), Y.c(pays, "flat", "unit"), Y.c(pays, "amount"), Y.c(pays, "status")
        P = pd.DataFrame({"d": pays[pd_].map(Y.todate), "flat": pays[pf].astype(str), "a": pays[pa].map(Y.n), "st": pays[ps].astype(str) if ps else "Success"})
        P = P[P["st"].str.match(r"(?i)success$|success\b(?!.*advance)|^paid") | P["st"].str.fullmatch(r"(?i)success")]
        pays_by = {k: sorted(zip(g["d"], g["a"])) for k, g in P.groupby(P["flat"].map(Y.fk))}
        for fl, g in B.groupby(B["flat"].map(Y.fk)):
            led = S["by_flat"].get(fl)
            if not led: continue
            p0 = Y.position(D, S, led, S["fy0"] - pd.Timedelta(days=1))          # dues brought forward (Tally opening bills)
            ob = [dict(due=b["due"], amt=b["open"], prin=b["open"], open=b["open"]) for b in p0["open"]]
            pp = pays_by.get(fl, []); pi = 0; miss = 0.0; rows = []
            for b in g.sort_values("d").itertuples():
                while pi < len(pp) and pp[pi][0] < b.d:
                    rem = pp[pi][1]
                    for o in ob:
                        if rem <= 0: break
                        t = min(rem, o["open"]); o["open"] -= t; rem -= t
                    pi += 1
                due = sum(o["open"] * (o["prin"] / o["amt"] if o["amt"] else 1) for o in ob if o["due"] + pd.Timedelta(days=after) < b.d)
                should = round(max(0.0, due) * rate / 12)
                if should - b.int > 0.5:
                    miss += should - b.int; rows.append([b.no, str(b.d.date()), inr(due), inr(should), inr(b.int)])
                ob.append(dict(due=b.due if pd.notna(b.due) else b.d, amt=b.amt, prin=b.amt - b.int, open=b.amt))
            if miss > 0.5:
                f0 = S["flat"][led]; rule = g["rule"].iloc[-1]
                Y.add(F, ctx, ID, "interest_not_levied", f"{f0}: bye-law interest ₹{inr(miss)} not charged ({len(rows)} bill{'s' if len(rows) > 1 else ''})", miss, miss,
                      "Interest rule not applied to this flat in the billing system",
                      f"{rate * 100:.0f}% p.a. on dues unpaid more than {after} days after the due date, charged in the next bill; recomputed from the bills and payments. "
                      + (f"Billing-system interest rule: '{rule}'." if rule and rule != "nan" else ""), "Member bills + payments + Tally opening dues",
                      "Levy the interest in the next bill (or record the committee's waiver)", led, party=led, flat=f0,
                      severity="low" if miss < 1000 else "medium", risk="leakage",
                      cols=["Bill", "Bill date", "Overdue principal ₹", "Bye-law interest ₹", "Billed ₹"], rows=rows)
    # waivers
    R = Y.resolutions(ctx)
    if R is None: Y.need(ctx, F, ID, "committee resolutions register", "mc_minutes")
    MC = Y.committee(ctx); rpat = S["C"]["resolution_pattern"]
    v = X.vlive(D, "Credit Note", "Journal"); v = v[v["NARRATION"].astype(str).str.contains(r"(?i)waive")]
    L = D["L_live"]; mem = set(S["members"])
    for r in v.itertuples():
        ml = L[(L["voucher_key"] == r.voucher_key) & L["ledger"].isin(mem) & (L["a"] > 0)]
        if ml.empty: continue
        led = ml["ledger"].iloc[0]; amt = float(ml["a"].sum()); f0 = S["flat"][led]
        refs = re.findall(rpat, str(r.NARRATION))
        ok = bool(R) and any(x["no"] in refs and (f0 in x["text"] or Y.fk(f0) in Y.fk(x["text"])) for x in R) if refs else False
        if ok: continue
        role = MC.get(Y.fk(f0), "")
        Y.add(F, ctx, ID, "waiver_without_resolution", f"Interest waiver {r.VOUCHERNUMBER} ₹{inr(amt)} to {f0}" + (f" - the {role}'s own flat" if role else "") + " - no committee resolution",
              amt, amt, "Waiver granted outside the committee", f"Narration: '{str(r.NARRATION)[:120]}'. A waiver needs a resolution recorded in the minutes"
              + (f"; resolution {', '.join(refs)} not found for this flat" if refs else "; none is quoted") + (f". {f0} belongs to the {role} (conflict of interest)." if role else "."),
              "Tally + resolutions register", "Committee to ratify or reverse the waiver", r.VOUCHERNUMBER, party=led, flat=f0, vouchers=r.VOUCHERNUMBER,
              severity="high" if role else "medium", risk="control_violation",
              cols=["Voucher", "Date", "Flat", "Amount ₹"], rows=[[r.VOUCHERNUMBER, str(r.d.date()), f0, inr(amt)]])
    return ""


SPECS = {
    "interest_not_levied": dict(type="interest_levy", label="Levy bye-law interest", to="accountant", cc=["treasurer"], ask="Add the interest to the member's next bill, or record the committee's decision to waive it.",
                                responses=["Levied in the next bill", "Waived by resolution"], days=7, closure="The interest appears in the next bill / Tally"),
    "waiver_without_resolution": dict(type="waiver_ratification", label="Waiver needs a resolution", to="managing_committee", cc=["treasurer"], ask="Ratify the waiver at the next committee meeting or reverse it.",
                                      responses=["Ratified - resolution recorded", "Reversed in Tally"], days=14, closure="A resolution is recorded or the credit note is reversed"),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["interest_not_levied"]), LABEL)
