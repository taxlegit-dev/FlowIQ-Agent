"""
UC57 - Society charges and amenities (housing society). Code is needed: every bill, move, booking and NOC is matched to Tally.

billed_on_wrong_area     bills raised on a smaller area than the flat register's super area: gap x the bill's own rate per sq ft
move_not_billed          move-in / move-out in the resident app with no Tally bill carrying its request number
amenity_unpaid           booking used (event date passed) still unpaid
amenity_complimentary    booking given free to a committee member's flat (the society's own events are left out)
noc_with_dues            NOC issued while the flat had bills overdue more than arrears_restriction_days
amenity_while_defaulting paid booking for a flat with bills overdue more than arrears_restriction_days on the event date
Data: Tally; registers flat_register, society_bills, move_register, amenity_bookings, noc_register, committee_members.
"""
import re
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC57"
WHY = "charge not billed / collected"
LABEL = "Charges and amenities"


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID); asof = S["asof"]
    if not S["members"]: return "Not applicable: no member ledgers (Sundry Debtors) in Tally"
    v = D["live"]; txt = " ".join(v["REFERENCE"].astype(str) + " " + v["NARRATION"].astype(str))
    MC = Y.committee(ctx); arrears = int(U.get("arrears_restriction_days", 90))
    # (a) billing area
    fr, bl = Y.reg(ctx, "flat_register"), Y.reg(ctx, "society_bills")
    if fr is None: Y.need(ctx, F, ID, "flat register with super area (conveyance deed)", "flat_register")
    elif bl is None: Y.need(ctx, F, ID, "member bills register", "society_bills")
    else:
        cf, cs = Y.c(fr, "flat"), Y.c(fr, "super_area", "billing_area", "area")
        sup = {Y.fk(a): Y.n(b) for a, b in zip(fr[cf], fr[cs])}
        bf, ba, bn, bd, bt, bi, bg, bp = (Y.c(bl, "flat", "unit"), Y.c(bl, "billing_area", "area"), Y.c(bl, "bill_no", "bill"), Y.c(bl, "bill_date", "date"),
                                          Y.c(bl, "bill_amount", "amount", "total"), Y.c(bl, "interest"), Y.c(bl, "gst"), Y.c(bl, "parking"))
        if ba:
            B = pd.DataFrame({"flat": bl[bf].astype(str), "area": bl[ba].map(Y.n), "no": bl[bn], "d": bl[bd].map(Y.todate), "amt": bl[bt].map(Y.n),
                              "x": (bl[bi].map(Y.n) if bi else 0) + (bl[bg].map(Y.n) if bg else 0) + (bl[bp].map(Y.n) if bp else 0)})
            for fl, g in B.groupby(B["flat"].map(Y.fk)):
                s = sup.get(fl)
                if not s: continue
                sh = g[(g["area"] > 0) & (g["area"] < s - 0.5)].sort_values("d")
                if sh.empty: continue
                rows = [[r.no, str(r.d.date()), inr(r.area), inr(s), f"{(r.amt - r.x) / r.area:.2f}", f"{(s - r.area) * (r.amt - r.x) / r.area:,.2f}"] for r in sh.itertuples()]
                a = round(sum((s - r.area) * (r.amt - r.x) / r.area for r in sh.itertuples()), 2)
                led = S["by_flat"].get(fl, ""); f0 = sh["flat"].iloc[0]
                Y.add(F, ctx, ID, "billed_on_wrong_area", f"{f0} billed on {inr(sh['area'].iloc[0])} sq ft instead of {inr(s)} sq ft since {sh['d'].iloc[0]:%b-%Y} - ₹{inr(a)} under-billed",
                      a, a, "Flat profile in the billing system carries the wrong area (e.g. carpet area re-entered after a resale)",
                      f"Flat register super area {inr(s)} sq ft; {len(sh)} bills on {inr(sh['area'].iloc[0])} sq ft at the bill's own rate per sq ft.",
                      "Flat register + member bills", "Correct the flat profile and raise a supplementary bill for the gap", fl, party=led, flat=f0,
                      vouchers=", ".join(sh["no"].astype(str).head(3)), severity="medium", risk="leakage",
                      cols=["Bill", "Date", "Billed sq ft", "Correct sq ft", "Rate ₹/sq ft", "Under-billed ₹"], rows=rows)
        else: Y.need(ctx, F, ID, "billing area column in the member bills register", "society_bills")
    # (b) moves
    mv = Y.need_or(ctx, F, ID, "move-in / move-out register", "move_register")
    if mv is not None:
        ci, cf, ct, cr, cd, cs, cc = (Y.c(mv, "request_id", "id", "request"), Y.c(mv, "flat", "unit"), Y.c(mv, "type"), Y.c(mv, "resident_type"),
                                      Y.c(mv, "scheduled_date", "date"), Y.c(mv, "status"), Y.c(mv, "charges"))
        for _, r in mv.iterrows():
            rid = str(r[ci]).strip()
            if not rid or rid in txt or (cs and re.search(r"(?i)cancel|reject", str(r[cs]))): continue
            d = Y.todate(r[cd]) if cd else pd.NaT
            if pd.notna(d) and d > asof: continue
            out = re.search(r"(?i)out", str(r[ct]))
            fee = float(U.get("move_out_fee", 0)) if out else float(U.get("move_in_fee", 0)) + (float(U.get("tenant_registration_fee", 0)) if cr and re.search(r"(?i)tenant", str(r[cr])) else 0)
            led = Y.member_of(S, r[cf]) or ""
            Y.add(F, ctx, ID, "move_not_billed", f"{r[cf]}: {str(r[ct]).lower()} on {d:%d-%b-%Y} ({rid}) not billed - ₹{inr(fee)}", fee, fee, "Move charges not raised",
                  f"The resident app shows the {str(r[ct]).lower()} {str(r[cs]).lower() if cs else ''}; no Tally bill carries {rid}. Charge per the rules sheet (general-body rates).",
                  "Move register + Tally", "Raise a supplementary bill", rid, party=led, flat=str(r[cf]), severity="low", risk="leakage",
                  cols=["Request", "Flat", "Type", "Date", "Charge ₹"], rows=[[rid, r[cf], r[ct], str(d.date()) if pd.notna(d) else "", inr(fee)]])
    # (c) amenity bookings
    am = Y.need_or(ctx, F, ID, "amenity bookings register", "amenity_bookings")
    if am is not None:
        ci, cf, cd, ca, cs, cp, cn = (Y.c(am, "booking_id", "id"), Y.c(am, "flat", "unit"), Y.c(am, "event_date", "date"), Y.c(am, "charges", "amount"),
                                      Y.c(am, "payment_status", "status"), Y.c(am, "purpose"), Y.c(am, "amenity"))
        for _, r in am.iterrows():
            d = Y.todate(r[cd]); st = str(r[cs]); fl = str(r[cf]); led = Y.member_of(S, fl) or ""; amt = Y.n(r[ca]); bid = str(r[ci])
            what = str(r[cn]).lower() if cn else "amenity"
            if re.search(r"(?i)pending|unpaid|due", st) and pd.notna(d) and d < asof:
                Y.add(F, ctx, ID, "amenity_unpaid", f"{fl}: {what} {bid} used on {d:%d-%b-%Y} - ₹{inr(amt)} unpaid", amt, amt, "Booking used without payment",
                      f"Booking status '{st}' after the event date; no receipt.", "Amenity bookings", "Charge the booking to the member's account", bid, party=led, flat=fl,
                      severity="low", risk="leakage", cols=["Booking", "Flat", "Event date", "Charge ₹"], rows=[[bid, fl, str(d.date()), inr(amt)]])
            elif re.search(r"(?i)complimentary|free|waived", st):
                role = MC.get(Y.fk(fl), "")
                if not role: continue                                   # the society's own event, not a member booking
                Y.add(F, ctx, ID, "amenity_complimentary", f"{what.capitalize()} {bid} ({d:%d-%b-%Y}) given free to {fl} - {role}", amt, amt, "Free use by a committee member without a policy",
                      f"Purpose '{r[cp] if cp else ''}'. No committee resolution allows complimentary bookings.", "Amenity bookings + committee register",
                      "Committee to charge the booking or adopt a written policy", bid, party=led, flat=fl, severity="medium", risk="control_violation",
                      cols=["Booking", "Flat", "Role", "Event date", "Charge ₹"], rows=[[bid, fl, role, str(d.date()) if pd.notna(d) else "", inr(amt)]])
            elif re.search(r"(?i)^paid", st) and led and pd.notna(d):
                od = Y.overdue(Y.position(D, S, led, d), d, arrears)
                if od:
                    a = round(sum(b["open"] for b in od), 2)
                    Y.add(F, ctx, ID, "amenity_while_defaulting", f"{fl} booked the {what} ({d:%d-%b-%Y}) while ₹{inr(a)} was over {arrears} days overdue", a, 0.0,
                          "Amenities given to a member in arrears", f"Bye-laws let the committee suspend amenity bookings for members in arrears beyond {arrears} days.",
                          "Amenity bookings + Tally", "Committee to apply the amenity restriction policy", bid, party=led, flat=fl, severity="low", risk="control_violation",
                          cols=["Booking", "Event date", "Overdue ₹", "Oldest (days)"], rows=[[bid, str(d.date()), inr(a), max((d - b["due"]).days for b in od)]])
    # (d) NOCs while in arrears
    nc = Y.need_or(ctx, F, ID, "NOC register", "noc_register")
    if nc is not None:
        ci, cf, cd, ct, cb, cdc = (Y.c(nc, "request_id", "noc_no", "id"), Y.c(nc, "flat", "unit"), Y.c(nc, "issued_on", "issue_date"), Y.c(nc, "type"),
                                   Y.c(nc, "issued_by"), Y.c(nc, "dues_cleared"))
        for _, r in nc.iterrows():
            d = Y.todate(r[cd]) if cd else pd.NaT; led = Y.member_of(S, r[cf])
            if pd.isna(d) or not led: continue
            p = Y.position(D, S, led, d); od = Y.overdue(p, d, arrears)
            if not od: continue
            a = round(sum(b["open"] for b in p["open"] if b["due"] < d), 2)
            Y.add(F, ctx, ID, "noc_with_dues", f"{r[ct] if ct else ''} NOC {r[ci]} issued to {r[cf]} on {d:%d-%b-%Y} with ₹{inr(a)} unpaid (oldest {max((d - b['due']).days for b in od)} days)".strip(),
                  a, a, "NOC issued without checking the ledger", f"NOC marked 'dues cleared: {r[cdc] if cdc else '-'}'" + (f" by {r[cb]}" if cb else "") + f"; Tally shows ₹{inr(a)} unpaid on the issue date.",
                  "NOC register + Tally", "Recover the dues (from the buyer / seller) before registration of the transfer", str(r[ci]), party=led, flat=str(r[cf]),
                  severity="high", risk="control_violation", cols=["NOC", "Issued on", "Dues ₹"], rows=[[r[ci], str(d.date()), inr(a)]])
    return ""


SPECS = {
    "billed_on_wrong_area": dict(type="supplementary_bill", label="Supplementary bill - area", to="accountant", cc=["treasurer"], ask="Correct the flat's billing area and raise a supplementary bill for the gap.",
                                 responses=["Profile corrected and billed", "Area is right - reason recorded"], days=7),
    "move_not_billed": dict(type="charge_bill", label="Bill move charges", to="accountant", cc=["treasurer"], ask="Raise the supplementary bill for the move.", responses=["Billed", "Waived by resolution"], days=7),
    "amenity_unpaid": dict(type="charge_bill", label="Charge unpaid booking", to="accountant", cc=["treasurer"], ask="Add the booking charge to the member's account.", responses=["Charged", "Paid - receipt found"], days=7),
    "amenity_complimentary": dict(type="policy_note", label="Complimentary booking", to="managing_committee", cc=["treasurer"], ask="Decide: charge the booking, or adopt a written policy for complimentary use.",
                                  responses=["Charged", "Policy adopted"], days=14),
    "amenity_while_defaulting": dict(type="policy_note", label="Booking while in arrears", to="managing_committee", cc=["secretary"], ask="Apply the bye-law restriction on amenities for members in arrears.",
                                     responses=["Policy applied", "Not applied - reason recorded"], days=14),
    "noc_with_dues": dict(type="noc_dues_recovery", label="NOC issued with dues", to="secretary", cc=["treasurer"], ask="Recover the dues before the transfer is recorded; check the ledger before every NOC.",
                          responses=["Dues recovered", "Plan agreed"], days=5),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["move_not_billed"]), LABEL)
