"""
UC22 - Duplicate / suspicious vendors (P2P-17; catalogue P2P-16). Code is needed: every supplier master is compared with every other
master and with the employee list.

Reason codes per supplier ledger (Tally masters; employee list from the evidence type employee_master when given):
  DUP_GSTIN / DUP_PAN   same GSTIN or PAN (GSTIN characters 3-12) on two supplier ledgers
  DUP_CONTACT           same mobile or e-mail on two supplier ledgers
  SIMILAR_NAME          near-identical names (punctuation / Pvt Ltd forms removed)
  CUSTOMER_SAME_ID      supplier GSTIN / PAN equals a customer's
  NO_KYC                no GSTIN, no PAN and no address
  EMPLOYEE_LINK         supplier mobile / e-mail matches an employee's
One finding per supplier (or pair); amount = purchases booked to it this year (exposure, not a loss).
"""
import re, difflib
import pandas as pd
from usecases import _lib as X

ID = "UC22"
WHY = "suspicious supplier master"
STOP = r"\b(pvt|private|ltd|limited|llp|co|company|and|&|the|m/s)\b"


def _nm(s): return re.sub(r"\s+", " ", re.sub(STOP, " ", re.sub(r"[^a-z0-9& ]", " ", str(s).lower()))).strip()
def _ph(s): d = re.sub(r"\D", "", str(s)); return d[-10:] if len(d) >= 10 else ""
def _pan(r):
    g = str(r.get("PARTYGSTIN") or "").strip().upper(); p = str(r.get("INCOMETAXNUMBER") or "").strip().upper()
    return p if re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", p) else (g[2:12] if len(g) == 15 else "")


def detect(D, F, ctx):
    from common import inr
    L = D["ledgers"].drop_duplicates("NAME")
    if L.empty: return "Missing: ledger masters not in the stored data"
    cr = X.ledgers_in(D, "Sundry Creditors"); dr = X.ledgers_in(D, "Sundry Debtors")
    S = L[L["NAME"].isin(cr)].copy(); C = L[L["NAME"].isin(dr)].copy()
    for df in (S, C):
        df["g"] = df["PARTYGSTIN"].fillna("").astype(str).str.upper().str.strip(); df["pan"] = df.apply(_pan, axis=1)
        df["ph"] = df["LEDGERMOBILE"].map(_ph) if "LEDGERMOBILE" in df else ""; df["em"] = df["EMAIL"].fillna("").astype(str).str.lower().str.strip() if "EMAIL" in df else ""
        df["nm"] = df["NAME"].map(_nm)
    E = X.register(ctx.cid, "employee_master")
    emp = {}
    if E is not None:
        cn, cm, ce = X.col(E, "name"), X.col(E, "mobile", "phone"), X.col(E, "email")
        for _, r in E.iterrows():
            if cm and _ph(r[cm]): emp[_ph(r[cm])] = str(r[cn])
            if ce and str(r[ce]).strip(): emp[str(r[ce]).strip().lower()] = str(r[cn])
    buys = X.lines(D, "Purchase", "Journal")
    spend = buys[buys["ledger"].isin(cr)].groupby("ledger")["a"].sum().abs().to_dict()
    reasons = {n: [] for n in S["NAME"]}
    rows = S.to_dict("records")
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            pair = []
            if a["g"] and a["g"] == b["g"]: pair.append("DUP_GSTIN")
            elif a["pan"] and a["pan"] == b["pan"]: pair.append("DUP_PAN")
            if (a["ph"] and a["ph"] == b["ph"]) or (a["em"] and a["em"] == b["em"]): pair.append("DUP_CONTACT")
            if a["nm"] and b["nm"] and difflib.SequenceMatcher(None, a["nm"], b["nm"]).ratio() >= 0.9: pair.append("SIMILAR_NAME")
            if pair:
                reasons[a["NAME"]].append((",".join(pair), b["NAME"])); reasons[b["NAME"]].append((",".join(pair), a["NAME"]))
    cids = {**{g: n for g, n in zip(C["g"], C["NAME"]) if g}, **{p: n for p, n in zip(C["pan"], C["NAME"]) if p}}
    for r in rows:
        if r["g"] and r["g"] in cids: reasons[r["NAME"]].append(("CUSTOMER_SAME_ID", cids[r["g"]]))
        elif r["pan"] and r["pan"] in cids: reasons[r["NAME"]].append(("CUSTOMER_SAME_ID", cids[r["pan"]]))
        addr = str(r.get("ADDRESS") or "").strip().lower()
        if not r["g"] and not r["pan"] and addr in ("", "nan", "[]"): reasons[r["NAME"]].append(("NO_KYC", ""))
        for k in (r["ph"], r["em"]):
            if k and k in emp: reasons[r["NAME"]].append(("EMPLOYEE_LINK", emp[k]))
    done = set()
    for n, rs in reasons.items():
        if not rs: continue
        codes = sorted({c for x, _ in rs for c in x.split(",")})
        others = sorted({o for _, o in rs if o})
        key = tuple(sorted([n] + [o for x, o in rs if x.startswith(("DUP_", "SIMILAR")) and o]))
        if key in done and not set(codes) - {"DUP_GSTIN", "DUP_PAN", "SIMILAR_NAME", "DUP_CONTACT"}: continue
        done.add(key)
        amt = spend.get(n, 0.0) + sum(spend.get(o, 0.0) for o in others if o in cr)
        risk = "fraud_risk" if {"EMPLOYEE_LINK", "NO_KYC"} & set(codes) else "control_violation"
        sev = "critical" if ("EMPLOYEE_LINK" in codes and "NO_KYC" in codes) else None
        F.add(ID, f"{n}: " + ", ".join(codes).replace("_", " ").lower() + (f" (with {', '.join(others[:3])})" if others else ""), amt, 0.0, "UC22." + "+".join(codes),
              "Supplier master looks duplicated or not genuine", "; ".join(f"{c.replace('_', ' ').lower()}{' - ' + o if o else ''}" for c, o in rs) + f"; purchases booked ₹{inr(amt)}",
              "Real-Tally" + (" + employee master" if "EMPLOYEE_LINK" in codes else ""), "KYC verification (GST / PAN / bank proof); merge or block the ledger",
              f"UC22|{'|'.join(key) if len(key) > 1 else n}", party=n, risk=risk, severity=sev, floor=0,
              extra="subtype=vendor;codes=" + "+".join(codes) + ";rows=" + X.enc_rows([[c.replace("_", " ").lower(), o or "-"] for c, o in rs]))
    F.status[f"{ID}_kpi"] = {"suppliers_checked": len(S), "employee_list": E is not None}
    if E is None: F.status[f"{ID}_review"] = "Missing: employee list (evidence type employee_master) - supplier-employee links not checked"
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "vendor_kyc", "Vendor KYC verification (internal)", X.who(x, "accounts_payable", "finance_head"), [], ["Reason", "Linked ledger / person"], rows,
                 f"Vendor master check: {f.party}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease verify the supplier (GST certificate, PAN, cancelled cheque, address) and decide: keep, merge the duplicate ledger, or block it. "
                 f"Payments should wait until this is done.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 ["Verified - genuine", "Merge ledgers", "Block supplier"], "Verification task sent to AP and the finance head", 5,
                 "Needs a person to finish (KYC documents)", "The decision is recorded; a blocked / merged ledger shows no new entries")
    return A, X.checks(f), "Supplier master duplicated or unverified"
