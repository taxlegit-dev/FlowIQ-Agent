"""
UC64 - Society certificates and insurance (housing society).

certificate_expired / certificate_due  each certificate / policy on the register with its validity date before the reporting date,
                                       or within alert_days after it
underinsured                           building sum insured (register text or column, e.g. 'Rs 68 Cr') below the reinstatement value
                                       (register column, or a resolution / valuation note 'reinstatement value ... Rs 124 Cr') by
                                       more than underinsurance_tolerance_pct
Data: registers certificates_register (or insurance_register), mc_minutes.
"""
import re
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC64"
WHY = "certificate / insurance gap"
LABEL = "Certificates and insurance"


def crore(s):
    m = re.search(r"(?:Rs\.?|₹)\s*([\d,.]+)\s*(cr|crore|lakh|lac|l)\b", str(s), re.I)
    if not m: return 0.0
    return Y.n(m.group(1)) * (1e7 if m.group(2).lower().startswith("cr") else 1e5)


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID); asof = S["asof"]
    reg = Y.reg(ctx, "certificates_register")
    ins = Y.reg(ctx, "insurance_register")
    if reg is None and ins is None: return Y.need(ctx, F, ID, "statutory certificates and insurance register (certificate, authority, valid until)", "certificates_register") or ""
    alert = int(U.get("alert_days", 60)); rows = pd.concat([x for x in (reg, ins) if x is not None], ignore_index=True)
    cc, ca, cu = Y.c(rows, "certificate", "policy", "document", "name"), Y.c(rows, "authority", "insurer", "issued_by"), Y.c(rows, "valid_until", "expiry", "valid_till", "to")
    si = 0.0; si_txt = ""; pol_end = None
    for _, r in rows.iterrows():
        name = str(r[cc]); vu = Y.todate(r[cu]) if cu else pd.NaT
        if re.search(r"(?i)building|fire", name) and re.search(r"(?i)insur|policy", name):
            si = crore(name) or Y.n(r[Y.c(rows, "sum_insured")]) if Y.c(rows, "sum_insured") else crore(name); si_txt = name; pol_end = vu
        if pd.isna(vu): continue
        days = (vu - asof).days
        if days > alert: continue
        Y.add(F, ctx, ID, "certificate_expired" if days < 0 else "certificate_due", f"{name}: {'expired' if days < 0 else 'expires'} {vu:%d-%b-%Y}" + (f" ({-days} days ago)" if days < 0 else f" (in {days} days)"),
              0, 0, "Renewal not started in time", f"Certificates register: {name}, {r[ca] if ca else ''}, valid until {vu.date()}.", "Certificates register",
              "Start the renewal now; keep the renewed certificate on file", name, party=str(r[ca]) if ca else name, severity="critical" if days < 0 else "high", risk="control_violation")
    if si:
        R = Y.resolutions(ctx) or []; rv = 0.0; src = ""
        crv = Y.c(rows, "reinstatement_value", "reinstatement")
        if crv: rv = max((Y.n(x) for x in rows[crv]), default=0.0); src = "register"
        if not rv:
            for x in R:
                if re.search(r"(?i)reinstatement", x["text"]):
                    rv = crore(x["text"][x["text"].lower().find("reinstatement"):]) or crore(x["text"]); src = x["no"]
        tol = float(U.get("underinsurance_tolerance_pct", 10)) / 100
        if rv and si < rv * (1 - tol):
            Y.add(F, ctx, ID, "underinsured", f"Building insured for ₹{si / 1e7:.0f} Cr against a reinstatement value of ₹{rv / 1e7:.0f} Cr - {100 - si / rv * 100:.0f}% under-insured"
                  + (f"; policy expires {pol_end:%d-%b-%Y}" if pol_end is not None and pd.notna(pol_end) else ""), 0, 0, "Sum insured not revised with the rebuilding cost",
                  f"Policy: {si_txt}. Reinstatement value from {src}. Under the average clause a claim is paid in the proportion sum insured / value at risk ({si / rv * 100:.0f}%).",
                  "Certificates register + resolutions", "Raise the sum insured to the reinstatement value at renewal", "building", party="Building insurance", severity="high", risk="control_violation")
    elif reg is not None and not si:
        F.status[f"{ID}_review"] = "Missing: building insurance sum insured not on the register - under-insurance not checked"
    return ""


SPECS = {
    "certificate_expired": dict(type="compliance_renewal", label="Renew certificate", to="estate_manager", cc=["secretary"], ask="Apply for the renewal now and file the renewed certificate.", responses=["Renewed - copy filed", "Applied - acknowledgement filed"], days=7),
    "certificate_due": dict(type="compliance_renewal", label="Renew certificate", to="estate_manager", cc=["secretary"], ask="Start the renewal before the expiry date.", responses=["Renewed - copy filed", "Applied - acknowledgement filed"], days=14),
    "underinsured": dict(type="insurance_review", label="Insurance sum insured", to="managing_committee", cc=["treasurer"], ask="Raise the building sum insured to the reinstatement value at the renewal.", responses=["Revised at renewal", "Kept - reason recorded"], days=30),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["certificate_due"]), LABEL)
