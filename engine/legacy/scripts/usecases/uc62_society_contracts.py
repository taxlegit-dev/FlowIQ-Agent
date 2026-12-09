"""
UC62 - Society vendor contracts and AMC (housing society). Code is needed: bills, gate visits and complaints are matched to each
contract's terms.

amc_covered_part_billed  a bill from a comprehensive-AMC vendor for a part the contract covers (contracts register 'covered parts',
                         text before 'EXCLUDED'); the AMC fee bills themselves are left out
missed_pm_visit          per asset the contract visits ('1 per lift'): months in the contract period up to the reporting date with no
                         gate visit naming that asset; penalty from the contract's penalty text
repeat_repair            one asset with repeat_ticket_count or more helpdesk tickets, and its repair bills in Tally
vendor_related_party     a vendor's mobile / e-mail in Tally is a resident's (or a committee member's) contact
Data: registers contracts_register, gate_register, helpdesk_tickets, residents_register, committee_members; Tally.
"""
import re, collections
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC62"
WHY = "contract terms not applied"
LABEL = "Contracts and AMC"


def _norm_txt(s):
    return set(re.findall(r"[a-z0-9]+", re.sub(r"\bno\.?\s*", " ", str(s).lower())))


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID); asof = S["asof"]
    L = D["L_live"]; v = D["live"].drop_duplicates("voucher_key").set_index("voucher_key"); vno = S["vno"]
    cred = D["lp"]
    vendors = {l for l, g in cred.items() if g == "Sundry Creditors"}
    tax = {l for l in D["lp"] if D["lp"][l] == "Duties & Taxes"}
    def bills_of(name, gross=False):
        """[(voucher, amount)] of the vendor's bills: the cost before tax, or with GST (gross=True)."""
        ks = L[(L["ledger"] == name) & (L["a"] > 0)]["voucher_key"].unique()
        dr = L[L["voucher_key"].isin(ks) & (L["a"] < 0)]
        if not gross: dr = dr[~dr["ledger"].isin(tax)]
        return [(k, float(-g["a"].sum())) for k, g in dr.groupby("voucher_key")]
    ct = Y.need_or(ctx, F, ID, "contracts register (vendor, covered parts, visits per month, penalty)", "contracts_register")
    if ct is not None:
        cv, cp, cvis, cpen, csv_, cs, ce = (Y.c(ct, "vendor"), Y.c(ct, "covered_parts", "scope", "covered"), Y.c(ct, "visits_per_month", "visits"), Y.c(ct, "penalty"),
                                            Y.c(ct, "service"), Y.c(ct, "start"), Y.c(ct, "end"))
        gt = Y.reg(ctx, "gate_register")
        for _, r in ct.iterrows():
            vend = str(r[cv]).strip()
            if vend not in vendors: continue
            # covered parts billed separately
            if cp and str(r[cp]).strip() and str(r[cp]).lower() != "nan":
                cov = [x.strip().lower() for x in re.split(r"(?i)excluded\s*:", str(r[cp]))[0].split(":")[-1].split(",") if len(x.strip()) > 2]
                gross = dict(bills_of(vend, gross=True))
                for k, base in bills_of(vend):
                    nar = str(v.at[k, "NARRATION"]).lower() if k in v.index else ""; amt = gross.get(k, base)
                    hit = [p for p in cov if p in nar]
                    if not hit or re.search(r"(?i)\bamc\b|annual maintenance|comprehensive", nar): continue
                    Y.add(F, ctx, ID, "amc_covered_part_billed", f"{vend} billed ₹{inr(base)} + GST for '{str(v.at[k, 'NARRATION'])[:70]}' - covered by the comprehensive AMC", amt, amt,
                          "Part covered by the AMC billed separately", f"Contract covers: {', '.join(cov[:8])}. Matched '{hit[0]}'. Ask for a credit note (incl. GST).",
                          "Contracts register + Tally", "Ask the vendor for a credit note", k, party=vend, vouchers=vno.get(k, ""), severity="medium", risk="leakage",
                          cols=["Bill", "Date", "Narration", "Amount ₹"], rows=[[vno.get(k, ""), str(v.at[k, "d"].date()), str(v.at[k, "NARRATION"])[:60], inr(amt)]])
            # preventive visits
            if cvis and gt is not None and re.search(r"\d", str(r[cvis])):
                m = re.search(r"(\d+)\s*per\s+([a-z]+)", str(r[cvis]), re.I)
                per = int(re.search(r"\d+", str(r[cvis])).group(0)); unit = m.group(2) if m else ""
                gc, gp, gd = Y.c(gt, "company", "vendor"), Y.c(gt, "purpose"), Y.c(gt, "entry_time", "date")
                if not (gc and gp and gd) or not unit: continue
                G = gt[gt[gc].astype(str).str.lower() == vend.lower()]
                seen = collections.Counter()
                for p, d in zip(G[gp], G[gd]):
                    a = re.search(rf"(?i)\b{re.escape(unit)}\s+([A-Z]?\d+[A-Z]?)\b", str(p)); dd = Y.todate(d)
                    if a and pd.notna(dd): seen[(a.group(1).upper(), dd.strftime("%Y-%m"))] += 1
                assets = sorted({a for a, _ in seen})
                if not assets: continue
                st = Y.todate(r[cs]) if cs else S["fy0"]; st = st if pd.notna(st) else S["fy0"]
                months = [p.strftime("%Y-%m") for p in pd.period_range(max(st, S["fy0"]), asof, freq="M") if p.end_time.normalize() <= asof]
                miss = [(a, mo) for a in assets for mo in months if seen[(a, mo)] < per]
                if miss:
                    pen = (Y.rs_amounts(r[cpen]) or [0])[0] if cpen else 0.0
                    Y.add(F, ctx, ID, "missed_pm_visit", f"{vend}: {len(miss)} preventive visits not made ({', '.join(f'{a} {pd.Timestamp(mo + chr(45) + chr(48) + chr(49)):%b}' for a, mo in miss[:6])})"
                          + (f" - ₹{inr(pen * len(miss))} penalty" if pen else ""), pen * len(miss), pen * len(miss), "Scheduled visits skipped",
                          f"Contract: {r[cvis]}; penalty: {r[cpen] if cpen else 'not stated'}. Visits counted from gate entries naming the {unit} ({len(assets)} {unit}s seen).",
                          "Contracts register + gate register", "Deduct the penalty from the next AMC bill and insist on the visit schedule", vend + "|visits", party=vend,
                          severity="low", risk="leakage", cols=[unit.capitalize(), "Month"], rows=[[a, mo] for a, mo in miss])
    # repeated breakdowns
    hd = Y.reg(ctx, "helpdesk_tickets")
    if hd is None: Y.need(ctx, F, ID, "helpdesk / complaint tickets", "helpdesk_tickets")
    else:
        ca, cdt = Y.c(hd, "asset"), Y.c(hd, "raised_on", "date")
        if ca:
            cnt = collections.Counter(str(a).strip() for a in hd[ca] if str(a).strip() and str(a).strip().lower() not in ("nan", "asset"))
            for asset, n in cnt.items():
                if n < int(U.get("repeat_ticket_count", 4)): continue
                words = _norm_txt(asset)
                reps = [(k, a) for name in vendors for k, a in bills_of(name) if k in v.index and words <= _norm_txt(v.at[k, "NARRATION"])]
                if len(reps) < 2: continue
                ds = sorted(v.at[k, "d"] for k, _ in reps)
                if (ds[-1] - ds[0]).days < int(U.get("repeat_min_span_days", 60)): continue   # one job billed in parts is not a repeat repair
                spent = sum(a for _, a in reps); vend = v.at[reps[0][0], "PARTYLEDGERNAME"] if "PARTYLEDGERNAME" in v else ""
                Y.add(F, ctx, ID, "repeat_repair", f"{asset}: {n} breakdowns and {len(reps)} repairs costing ₹{inr(spent)} - replace instead of repairing", spent, 0.0,
                      "Asset at the end of its life repaired again and again", f"Helpdesk shows {n} tickets for {asset}; repair bills total ₹{inr(spent)}.",
                      "Helpdesk + Tally", "Committee to decide on replacement (with quotations)", asset, party=str(vend), vouchers=", ".join(vno.get(k, "") for k, _ in reps[:6]),
                      severity="medium", risk="leakage", cols=["Bill", "Date", "Amount ₹"], rows=[[vno.get(k, ""), str(v.at[k, "d"].date()), inr(a)] for k, a in reps])
    # vendors linked to residents
    res = Y.reg(ctx, "residents_register")
    if res is None: Y.need(ctx, F, ID, "residents register (flat, mobiles, e-mails)", "residents_register")
    else:
        cf = Y.c(res, "flat"); MC = Y.committee(ctx); cr = Y.c(res, "committee_role")
        contact = {}
        for col in [c_ for c_ in res.columns if re.search(r"mobile|phone|email", c_)]:
            for fl, val in zip(res[cf], res[col]):
                k = re.sub(r"\D", "", str(val))[-10:] if "mail" not in col else str(val).strip().lower()
                if k and len(k) >= 6: contact[k] = (str(fl), col.replace("_", " "))
        led = S["led"]
        for vend in vendors:
            if vend not in led.index: continue
            for col in ("LEDGERMOBILE", "EMAIL"):
                if col not in led: continue
                val = str(led.at[vend, col] or ""); k = re.sub(r"\D", "", val)[-10:] if col != "EMAIL" else val.strip().lower()
                if not k or k not in contact: continue
                fl, what = contact[k]; role = MC.get(Y.fk(fl), "")
                spend = sum(a for _, a in bills_of(vend))
                Y.add(F, ctx, ID, "vendor_related_party", f"{vend}: {('mobile' if col != 'EMAIL' else 'e-mail')} matches the {what} of {fl}" + (f" ({role})" if role else ""), spend, 0.0,
                      "Vendor related to a resident / committee member, not disclosed", f"Vendor master {('mobile' if col != 'EMAIL' else 'e-mail')} is registered for {fl} in the residents register. "
                      f"Bye-laws require disclosure and committee approval. Spend this year ₹{inr(spend)}.", "Tally vendor master + residents register",
                      "President to obtain the disclosure; committee to review the vendor's bills", vend + "|rp", party=vend,
                      severity="critical" if role else "high", risk="fraud_risk")
                break
    return ""


SPECS = {
    "amc_covered_part_billed": dict(type="amc_claim", label="AMC credit note", to="party", cc=["estate_manager"], ask="This part is covered by our comprehensive AMC. Please issue a credit note for the bill (including GST).",
                                    responses=["Credit note received", "Not covered - clause quoted"], days=7),
    "missed_pm_visit": dict(type="sla_penalty", label="Missed visit penalty", to="party", cc=["estate_manager"], ask="The preventive visits above were not made. The contract penalty will be deducted from the next bill.",
                            responses=["Penalty accepted", "Visit records sent"], days=7),
    "repeat_repair": dict(type="replace_decision", label="Repair or replace", to="managing_committee", cc=["estate_manager"], ask="Decide whether to replace the asset (with quotations) instead of further repairs.",
                          responses=["Replacement approved", "Repair continued - reason recorded"], days=30),
    "vendor_related_party": dict(type="conflict_review", label="Related vendor", to="president", cc=["managing_committee"], ask="Obtain the written disclosure and put the vendor's bills before the committee.",
                                 responses=["Disclosed and reviewed", "Not related - explained"], days=7),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["amc_covered_part_billed"]), LABEL)
