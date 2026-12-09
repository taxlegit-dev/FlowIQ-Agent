"""_society.py - shared helpers for the housing-society use cases UC55-UC65 (not a use case: discover() loads uc*.py only).

Tally is the primary source: member ledgers are the Sundry Debtors ledgers (builder / non-member groups told apart by the
group name), dues are rebuilt first-in-first-out from the bills and receipts in Tally. The society's other systems (resident
app, payment gateway, prepaid meters, DG log book, contracts, minutes ...) come in as registers through the evidence sources
(config/evidence_types.yaml); a register that is not there makes only the checks that need it report "Missing", never assumed.
Every setting is in config/rules.yaml > society (per company: config/companies/<id>/rules.yaml). Nothing here names a society.
"""
import re, datetime as dt
import pandas as pd
from usecases import _lib as X
from common import fnum, inr

DEFAULTS = {
    "member_groups_regex": "",                       # blank = every Sundry Debtors ledger that is not builder / non-member
    "builder_groups_regex": r"(?i)builder|developer|unsold|promoter",
    "nonmember_groups_regex": r"(?i)non.?member|commercial|telecom|others",
    "flat_key_pattern": r"^\s*(\S+)",                # the flat number at the start of a member ledger name
    "suspense_ledger_regex": r"(?i)suspense|unidentified",
    "member_income_regex": r"(?i)maintenance|\bcam\b|member contribution|common area",
    "resolution_pattern": r"(?i)\b(?:MC|GBM|AGM|RES)[/\- ]?\d{2,4}(?:-\d{2})?/\d+",
}


def cfg(ctx):
    return {**DEFAULTS, **((ctx.R.get("society") or {}) if ctx is not None else {})}


def fk(s):
    """Flat key for matching across systems: upper case, letters and digits only ('A-0101' -> 'A0101', 'T(8)-PH4' -> 'T8PH4')."""
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def todate(s):
    """A date (time of day dropped) from ISO, YYYYMMDD or day-first text; NaT when empty / not a date."""
    d = _todate(s)
    return d.normalize() if pd.notna(d) else d


def _todate(s):
    s = str(s or "").strip()
    if not s or s.lower() in ("nan", "none", "nat"): return pd.NaT
    if re.match(r"^\d{4}-\d{2}-\d{2}", s): return pd.to_datetime(s[:19], errors="coerce")
    if re.match(r"^\d{8}$", s): return pd.to_datetime(s, format="%Y%m%d", errors="coerce")
    return pd.to_datetime(s, errors="coerce", dayfirst=True)


MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def mkey(s):
    """'Aug-2026', 'August 2026', '2026-08', '08/2026', a date -> '2026-08'; '' when not a month."""
    s = str(s or "").strip()
    m = re.match(r"^(20\d\d)-(\d{1,2})\b", s)
    if m: return f"{m.group(1)}-{int(m.group(2)):02d}"
    m = re.match(r"^([A-Za-z]{3})[a-z]*[\s\-']+(20\d\d)$", s)
    if m and m.group(1).lower() in MON: return f"{m.group(2)}-{MON[m.group(1).lower()]:02d}"
    m = re.match(r"^(\d{1,2})[/\-](20\d\d)$", s)
    if m: return f"{m.group(2)}-{int(m.group(1)):02d}"
    d = todate(s)
    return "" if pd.isna(d) else d.strftime("%Y-%m")


def n(v):
    return X.num(v)


# ----------------------------------------------------------------------------- registers (documents from the evidence sources)
_REG = {}


def reg(ctx, kind):
    """All files of an evidence type stacked, columns normalised (see _lib._documents); None when the society has not added it."""
    k = (ctx.cid, kind)
    if k not in _REG: _REG[k] = X._documents(ctx.cid, kind, all_files=True)
    return _REG[k]


def c(df, *names):
    return X.col(df, *names)


def need(ctx, F, uc, label, kind):
    """Note a register a check needed and did not find (shown on the use case as Missing; the check is skipped)."""
    m = F.status.setdefault(f"{uc}_missing", {"count": 0, "what": "data for some checks", "detail": "Missing: "})
    item = f"{label} (evidence type '{kind}')"
    if item not in m["detail"]:
        m["count"] += 1
        m["detail"] += ("; " if m["detail"] != "Missing: " else "") + item
    return None


def need_or(ctx, F, uc, label, kind):
    df = reg(ctx, kind)
    return df if df is not None and not df.empty else need(ctx, F, uc, label, kind)


# ----------------------------------------------------------------------------- Tally views
_S = {}


def base(D, ctx):
    """Society view of the Tally data, built once per run: members, flats, groups, positions."""
    k = (ctx.cid, id(D))
    if k in _S: return _S[k]
    C = cfg(ctx)
    led = D["ledgers"].drop_duplicates("NAME").set_index("NAME") if not D["ledgers"].empty else pd.DataFrame()
    parent = led["PARENT"].astype(str).to_dict() if "PARENT" in led else {}
    deb = [l for l, g in D["lp"].items() if g == "Sundry Debtors"]
    rb, rn, rm = re.compile(C["builder_groups_regex"]), re.compile(C["nonmember_groups_regex"]), re.compile(C["member_groups_regex"] or ".")
    builder = {l for l in deb if rb.search(parent.get(l, "")) or rb.search(l)}
    nonmem = {l for l in deb if l not in builder and rn.search(parent.get(l, ""))}
    members = [l for l in deb if l not in nonmem and (l in builder or rm.search(parent.get(l, "")))]
    pat = re.compile(C["flat_key_pattern"])
    flat = {}
    for l in members:
        m = pat.search(l); flat[l] = (m.group(1) if m and m.groups() else (m.group(0) if m else l)).strip()
    by_flat = {fk(v): l for l, v in flat.items()}
    asof = pd.Timestamp(D["asof"]); fy0 = pd.Timestamp(year=asof.year if asof.month >= 4 else asof.year - 1, month=4, day=1)
    S = {"C": C, "led": led, "parent": parent, "members": members, "builder": builder, "nonmember": nonmem, "flat": flat, "by_flat": by_flat,
         "asof": asof, "fy0": fy0, "vno": D["vouchers"].drop_duplicates("voucher_key").set_index("voucher_key")["VOUCHERNUMBER"].astype(str).to_dict(),
         "pos": {}}
    _S[k] = S
    return S


def member_of(S, flat):
    return S["by_flat"].get(fk(flat))


def cp_days(s):
    m = re.search(r"\d+", str(s or ""))
    return int(m.group(0)) if m else 0


def position(D, S, ledger, upto=None):
    """Dues of one member ledger rebuilt first-in-first-out from Tally: opening bills, every debit (a bill, due on its date plus
    the bill's credit period), every credit (receipt, credit note, journal) settling the oldest bill first.
    {bal (debit +), open: [{ref, date, due, amt, open}], advance, last_receipt, receipts: [(date, amount, voucher_key)]}"""
    key = (ledger, None if upto is None else pd.Timestamp(upto))
    if key in S["pos"]: return S["pos"][key]
    upto = S["asof"] if upto is None else pd.Timestamp(upto)
    if "_L" not in S:
        L = D["L_live"]; S["_L"] = L[L["ledger"].isin(set(S["members"]))].sort_values("d")
        B = X.bills(D)
        S["_B"] = B[B["ledger"].isin(set(S["members"]))] if not B.empty else B
        br = D.get("bills_raw", pd.DataFrame())
        S["_O"] = br[br["PARENT"].isin(set(S["members"]))] if not br.empty and "PARENT" in br else pd.DataFrame()
    deb, cred, rec, last = [], 0.0, [], None
    ob = S["_O"][S["_O"]["PARENT"] == ledger] if not S["_O"].empty else S["_O"]
    for _, b in ob.iterrows():
        a = -fnum(b.get("OPENINGBALANCE", 0)); d0 = todate(b.get("BILLDATE"))
        if pd.isna(d0): d0 = S["fy0"] - pd.Timedelta(days=1)
        if a > 0: deb.append({"ref": str(b.get("NAME", "")), "date": d0, "due": d0 + pd.Timedelta(days=cp_days(b.get("BILLCREDITPERIOD"))), "amt": a})
        elif a < 0: cred += -a
    if ob.empty and ledger in S["led"].index:
        o = -fnum(S["led"].at[ledger, "OPENINGBALANCE"]) if "OPENINGBALANCE" in S["led"] else 0.0
        if o > 0: deb.append({"ref": "Opening", "date": S["fy0"] - pd.Timedelta(days=1), "due": S["fy0"] - pd.Timedelta(days=1), "amt": o})
        elif o < 0: cred += -o
    L = S["_L"][(S["_L"]["ledger"] == ledger) & (S["_L"]["d"] <= upto)]
    B = S["_B"][S["_B"]["ledger"] == ledger] if not S["_B"].empty else S["_B"]
    cpk = {} if B.empty else B[B["bill_type"].astype(str) == "New Ref"].groupby("voucher_key").agg(cp=("credit_period", "first"), ref=("bill_name", "first")).to_dict("index")
    for r in L.itertuples():
        if r.a < 0:
            x = cpk.get(r.voucher_key, {}); deb.append({"ref": x.get("ref") or S["vno"].get(r.voucher_key, ""), "date": r.d,
                                                        "due": r.d + pd.Timedelta(days=cp_days(x.get("cp"))), "amt": -r.a})
        elif r.a > 0:
            cred += r.a
            if str(r.BASETYPE) == "Receipt": last = r.d; rec.append((r.d, r.a, r.voucher_key))
    deb.sort(key=lambda z: z["date"]); c_ = cred; op = []
    for b in deb:
        t = min(c_, b["amt"]); c_ -= t
        if b["amt"] - t > 0.004: op.append(dict(b, open=round(b["amt"] - t, 2)))
    out = {"bal": round(sum(b["amt"] for b in deb) - cred, 2), "open": op, "advance": round(max(0.0, c_), 2), "last_receipt": last, "receipts": rec}
    S["pos"][key] = out
    return out


def overdue(p, on, days=0):
    on = pd.Timestamp(on)
    return [b for b in p["open"] if (on - b["due"]).days > days]


def resolutions(ctx):
    """Committee / general-body resolutions register (mc_minutes) as [{no, date, text}], or None."""
    m = reg(ctx, "mc_minutes")
    if m is None or m.empty: return None
    cn, cd = c(m, "resolution_no", "resolution", "res_no", "no"), c(m, "meeting_date", "date")
    txt = m.apply(lambda r: " ".join(str(v) for k, v in r.items() if not str(k).startswith("_")), axis=1)
    return [{"no": str(r[cn]) if cn else "", "date": todate(r[cd]) if cd else pd.NaT, "text": t} for (_, r), t in zip(m.iterrows(), txt)]


def find_res(R, pattern, *also):
    if not R: return []
    out = []
    for r in R:
        if re.search(pattern, r["text"], re.I) and all(re.search(re.escape(a), r["text"], re.I) for a in also if a): out.append(r)
    return out


def committee(ctx):
    """{flat key: role} from the committee members register (committee_members) or the residents register's role column."""
    out = {}
    m = reg(ctx, "committee_members")
    if m is not None:
        cf, cr = c(m, "flat"), c(m, "role", "designation", "position")
        if cf and cr: out.update({fk(r[cf]): str(r[cr]) for _, r in m.iterrows() if str(r[cr]).strip()})
    r_ = reg(ctx, "residents_register")
    if r_ is not None:
        cf, cr = c(r_, "flat"), c(r_, "committee_role", "role")
        if cf and cr: out.update({fk(r[cf]): str(r[cr]) for _, r in r_.iterrows() if str(r[cr]).strip() and fk(r[cf]) not in out})
    return out


def first_num(s, default=0.0):
    m = re.search(r"[\d,]+(?:\.\d+)?", str(s or ""))
    return fnum(m.group(0).replace(",", "")) if m else default


def rs_amounts(s):
    return [fnum(x.replace(",", "")) for x in re.findall(r"(?:Rs\.?|₹)\s*([\d,]+(?:\.\d+)?)", str(s or ""), re.I)]


# ----------------------------------------------------------------------------- findings and actions
def add(F, ctx, uc, sub, title, amount, impact, why, evidence, sources, action, key, *, party="", flat="", vouchers="", rows=None, cols=None,
        severity=None, risk="leakage"):
    U = ctx.thresholds(uc); floor = float(U.get("min_finding_rs", 0) or 0)
    if not amount: floor = 0                         # a finding with no money figure (a risk or compliance gap) is always shown
    ex = f"subtype={sub}"
    if flat: ex += f";flat={flat}"
    if cols: ex += ";cols=" + "~".join(str(x).replace("~", "-").replace(";", ",").replace("|", "/") for x in cols)
    if rows: ex += ";rows=" + X.enc_rows(rows)
    F.add(uc, title, round(float(amount or 0), 2), round(float(impact or 0), 2), f"{uc}.{sub}", why, evidence, sources, action,
          f"{uc}|{sub}|{key}", severity=severity, risk=risk, party=party, vouchers=vouchers, extra=ex, floor=floor)


def prep(f, x, spec, uc_label):
    """Build the Action Hub action for a society finding from its spec:
    spec = {type, label, to: 'party' | role, cc: [roles], ask, responses, days, closure, automation}"""
    sub = x["sub"]; co = x["co"]
    cols = [c_ for c_ in sub(f, "cols").split("~") if c_]
    rows = X.dec_rows(sub(f, "rows"))
    if cols: rows = [r[:len(cols)] + [""] * (len(cols) - len(r)) for r in rows]
    to = spec.get("to", "treasurer")
    rc = [x["party_rcpt"](x["C"], f.party)] if to == "party" else X.who(x, to)
    cc = X.who(x, *spec.get("cc", []))
    member = to == "party" and (x.get("D") or {}).get("lp", {}).get(f.party) == "Sundry Debtors"
    hello = "Dear Member" if member else ("Dear Sir / Madam" if to == "party" else "Hi")
    body = (f"{hello},\n\n{f.title}.\n\n{f.evidence_summary}\n" + ("{TABLE}\n" if cols else "") +
            f"\n{spec['ask']}\nRecord the decision: {{RESPOND}}\n\n{'Managing Committee' if to == 'party' else 'Accounts'}, {co}")
    A = X.action(x, spec["type"], spec["label"], rc, cc, cols, rows, f"{uc_label}: {f.title[:90]}", body, spec.get("responses", ["Done", "Not an issue - reason recorded"]),
                 spec.get("after", "Sent"), int(spec.get("days", 7)), spec.get("automation", "Needs a person to finish"),
                 spec.get("closure", "The correction is seen in Tally or the decision is recorded"))
    return A, X.checks(f), spec.get("cause", f.root_cause_hypothesis)
