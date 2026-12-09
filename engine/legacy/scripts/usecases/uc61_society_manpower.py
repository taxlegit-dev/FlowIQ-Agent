"""
UC61 - Society manpower billed vs present (housing society). Code is needed: deployment is counted man-day by man-day.

billed_not_present  per agency, category and month inside the attendance period: headcount x days (contract) vs distinct staff
                    checked in per day (gate attendance); deduction = absent man-days x monthly rate / days in the month
pf_coverage         agency PF return (ECR) UANs vs the agency's staff on the staff register / billed headcount
Contract headcount and rates are read from the contracts register text ('30 guards ... + 3 supervisors', 'Guard Rs 22,800 / month;
Supervisor Rs 27,500 / month'); categories are matched to the attendance categories by word.
Data: registers contracts_register, staff_attendance, staff_master, pf_ecr; Tally (agency bills for the months).
"""
import re, collections
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC61"
WHY = "manpower billed, not present"
LABEL = "Manpower"


def _stem(w):
    w = w.lower()
    return w[:-1] if w.endswith("s") and len(w) > 4 else w


def _words(s):
    return {_stem(w) for w in re.findall(r"[A-Za-z]{4,}", str(s)) if w.lower() not in ("staff", "shift", "shifts", "month", "posts", "with", "each")}


def deployment(r, cats):
    """[(category, headcount, monthly rate)] for one contract row, mapped to the attendance categories of that agency."""
    hc = Y.c(pd.DataFrame(columns=r.index), "headcount", "manpower", "deployment"); rt = Y.c(pd.DataFrame(columns=r.index), "rate")
    if not hc: return []
    heads = [(int(n), w) for n, w in re.findall(r"(\d+)\s+([A-Za-z][A-Za-z ]*?)(?=\s*(?:\(|\+|,|;|$))", str(r[hc]))]
    rates = []
    for part in re.split(r"[;\n]", str(r[rt]) if rt else ""):
        a = Y.rs_amounts(part)
        if a: rates.append((part.split("Rs")[0].split("₹")[0], a[0]))
    out = []
    for n, w in heads:
        ws = _words(w)
        cat = next((c for c in cats if ws & _words(c)), cats[0] if len(cats) == 1 and len(heads) == 1 else None)
        if not cat: continue
        rate = next((a for lab, a in rates if _words(lab) & (ws | _words(cat))), rates[0][1] if len(rates) == 1 else 0.0)
        out.append((cat, n, rate))
    return out


def detect(D, F, ctx):
    S = Y.base(D, ctx)
    ct = Y.need_or(ctx, F, ID, "contracts register (vendor, headcount, rate, billing basis)", "contracts_register")
    at = Y.need_or(ctx, F, ID, "staff attendance by day (staff id, agency, category, date)", "staff_attendance")
    if ct is None or at is None: return ""
    aa, ac, ad, ai = Y.c(at, "agency", "vendor"), Y.c(at, "category", "designation", "role"), Y.c(at, "date"), Y.c(at, "staff_id", "id", "uan")
    A = pd.DataFrame({"ag": at[aa].astype(str), "cat": at[ac].astype(str), "d": at[ad].map(Y.todate), "id": at[ai].astype(str)}).dropna(subset=["d"])
    d0, d1 = A["d"].min(), A["d"].max()
    months = [m for m in pd.period_range(d0, d1, freq="M") if m.start_time >= d0 and m.end_time.normalize() <= d1]
    pres = A.drop_duplicates(["ag", "cat", "d", "id"]).groupby(["ag", "cat", "d"]).size().to_dict()
    cv = Y.c(ct, "vendor"); cb = Y.c(ct, "billing_basis", "basis")
    L = D["L_live"]; vno = S["vno"]
    pr, pe = Y.reg(ctx, "staff_master"), Y.reg(ctx, "pf_ecr")
    for _, r in ct.iterrows():
        v = str(r[cv]).strip(); cats = sorted(A.loc[A["ag"].str.lower() == v.lower(), "cat"].unique())
        if not cats: continue
        dep = deployment(r, cats)
        if not dep: continue
        rows, tot = [], 0.0
        for m in months:
            nd = m.days_in_month
            for cat, hc, rate in dep:
                got = sum(pres.get((v, cat, m.start_time + pd.Timedelta(days=i)), 0) for i in range(nd))
                short = hc * nd - got
                if short > 0:
                    amt = short * rate / nd; tot += amt
                    rows.append([m.strftime("%b-%Y"), cat, hc * nd, got, short, inr(amt)])
        if tot > 0:
            bk = L[(L["ledger"] == v) & (L["a"] > 0) & (L["d"] >= months[0].start_time) & (L["d"] <= months[-1].end_time)]["voucher_key"].unique()
            pat = Y.reg(ctx, "patrol_summary"); pnote = ""
            if pat is not None and re.search(r"(?i)secur|guard", " ".join(cats)):
                re_, rc_ = Y.c(pat, "rounds_expected", "expected"), Y.c(pat, "rounds_completed", "completed")
                if re_ and rc_:
                    low = int((pat[rc_].map(Y.n) < pat[re_].map(Y.n)).sum()); pnote = f" Patrol rounds short on {low} of {len(pat)} nights." if low else ""
            Y.add(F, ctx, ID, "billed_not_present", f"{v}: billed for full deployment, attendance shows {inr(sum(x[4] for x in rows))} man-days absent ({months[0].strftime('%b')}-{months[-1].strftime('%b-%Y')}) - deduct ₹{inr(tot)}",
                  tot, tot, "Agency bills the contracted headcount, not the staff present",
                  f"Contract: {r[cb] if cb else 'per man-day'}; deployment " + "; ".join(f"{c} {n} @ ₹{inr(rt)}/month" for c, n, rt in dep) +
                  f". Man-days present from gate attendance by staff id ({d0.date()} to {d1.date()}; earlier months are not covered by attendance).{pnote}",
                  "Contracts + attendance + Tally", "Deduct the absent man-days from the next bill", v, party=v, vouchers=", ".join(vno.get(k, "") for k in bk[:6]),
                  severity="high", risk="leakage", cols=["Month", "Category", "Billed man-days", "Present", "Absent", "Deduction ₹"], rows=rows)
        # PF coverage
        if pe is not None:
            cu = Y.c(pe, "uan"); fn = pe["_file"].astype(str) if "_file" in pe else pd.Series([""] * len(pe))
            mine = pe[fn.str.lower().str.contains(re.escape(v.split()[0].lower()))] if cu else pe.iloc[0:0]
            if len(mine):
                ecr = set(mine[cu].astype(str).str.strip())
                hc = sum(n for _, n, _ in dep)
                roster = pr[pr[Y.c(pr, "agency", "vendor")].astype(str).str.lower() == v.lower()] if pr is not None and Y.c(pr, "agency", "vendor") else None
                miss = roster[~roster[Y.c(roster, "uan")].astype(str).str.strip().isin(ecr)] if roster is not None and Y.c(roster, "uan") else None
                if len(ecr) < hc:
                    Y.add(F, ctx, ID, "pf_coverage", f"{v}: PF return covers {len(ecr)} of {hc} billed staff - {hc - len(ecr)} without PF", 0, 0, "Agency not paying PF / ESI for all deployed staff",
                          "As principal employer the society is liable for the unpaid PF / ESI of contract workers; the contract requires the challan and staff list with each invoice.",
                          "Agency PF return + staff register", "Demand the PF challan and staff list; withhold the PF component until produced", v + "|pf", party=v, severity="high",
                          risk="control_violation", cols=["Staff ID", "Name", "UAN"],
                          rows=[[x[Y.c(roster, "staff_id", "id")], x[Y.c(roster, "name")], x[Y.c(roster, "uan")]] for _, x in miss.iterrows()] if miss is not None and len(miss) else [["", "", ""]][:0])
        elif re.search(r"(?i)secur|guard|housekeep|manpower", str(r.get(Y.c(ct, "service"), ""))):
            Y.need(ctx, F, ID, "agency PF return (ECR) with UANs", "pf_ecr")
    return ""


SPECS = {
    "billed_not_present": dict(type="attendance_deduction", label="Attendance deduction", to="party", cc=["treasurer", "estate_manager"],
                               ask="Your bill is for full deployment; gate attendance shows the absences above. Please issue a credit note for the absent man-days.",
                               responses=["Credit note received", "Attendance disputed - records sent"], days=7),
    "pf_coverage": dict(type="compliance_demand", label="PF / ESI compliance", to="party", cc=["treasurer"], ask="Please send the PF / ESI challan and the staff list covering every person deployed with us.",
                        responses=["Challan and list received", "Escalated to the committee"], days=7),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["billed_not_present"]), LABEL)
