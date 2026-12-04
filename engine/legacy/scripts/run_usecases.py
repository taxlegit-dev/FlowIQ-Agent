"""run_usecases.py - reads config/rules.yaml and runs UC1-UC5 for every company, then the plug-in use cases in scripts/usecases/ (UC6 onwards).

Every threshold comes from rules.yaml (nothing hard-coded). Output: findings/findings_latest.csv (one row per
finding, standard fields) + findings/history/findings_<date>.csv + findings/uc_status.json (per-UC status,
'0 findings, with reason', suppressed-below-materiality counts).
Evidence status per finding: Real-Tally / Missing (plus GSTR-2B / documents where a use case reads them).
is_demo is always False; the column is kept because finding IDs are derived from it.
Usage: python scripts/run_usecases.py [company_id]
"""
import glob, os, re, sys, traceback
import pandas as pd, numpy as np
sys.path.insert(0, os.path.dirname(__file__))
from common import cdir, read_csv, write_csv, read_json, write_json, rules, fnum, h, log, now, TODAY, company_ids, inr
from detect_changes import ledger_primary, remap_trial_balance

# ----------------------------------------------------------------------------- data access
def load(cid):
    def tx(n):
        ps = glob.glob(os.path.join(cdir(cid, "data", "transactions"), "*", "*", f"{n}.csv"))
        df = pd.concat([read_csv(p) for p in ps], ignore_index=True) if ps else pd.DataFrame()
        return df[df["is_active"] != "False"] if "is_active" in df else df
    D = {n: tx(n) for n in ("vouchers", "voucher_lines", "bill_allocations", "inventory_lines", "gst_lines")}
    for n in ("ledgers", "groups", "stock_items"): D[n] = read_csv(cdir(cid, "data", "masters", f"{n}.csv"))
    v = D["vouchers"]
    D["live"] = v[(v["ISCANCELLED"] != "Yes") & (v["ISOPTIONAL"] != "Yes")].copy()
    snaps = sorted(glob.glob(os.path.join(cdir(cid, "data", "balances"), "*")))
    D["snap"] = snaps[-1] if snaps else ""
    for n in ("bills_receivable", "bills_payable", "trial_balance", "stock_summary"):
        D[n] = read_csv(os.path.join(D["snap"], f"{n}.csv")) if D["snap"] else pd.DataFrame()
    D["lp"] = ledger_primary(D["ledgers"], D["groups"], cid)
    D["trial_balance"] = remap_trial_balance(D["trial_balance"], cid, D["ledgers"], D["groups"])   # company group_mapping
    from common import asof_date
    D["asof"] = asof_date(cid, D["live"]["txn_date"].max() if not D["live"].empty else None)   # companies.yaml as_of (default latest voucher)
    from common import overdue_as_of
    for n in ("bills_receivable", "bills_payable"):          # overdue days at the one reporting date (D["asof"])
        D[n] = overdue_as_of(D[n], cid, D["asof"])
    for k in ("vouchers", "live"):
        D[k]["amt"] = D[k]["total_debit"].map(fnum); D[k]["d"] = pd.to_datetime(D[k]["txn_date"])
    L = D["voucher_lines"]; L["a"] = L["amount"].map(fnum); L["d"] = pd.to_datetime(L["txn_date"])
    L["pg"] = L["ledger"].map(D["lp"]).fillna("")
    D["L_live"] = L[L["voucher_key"].isin(set(D["live"]["voucher_key"]))]
    D["bills_raw"] = read_csv(cdir(cid, "data", "masters", "bills_raw_latest.csv"))   # bill-wise details incl. opening bills
    return D

def party_advance(D, party):
    """What the party holds of ours today: a debit balance on a supplier / creditor ledger (we paid more than we owe). 0 when
    the ledger is nil or in credit. Trial balance sign: closing > 0 = credit."""
    tb = D["trial_balance"]
    if tb.empty: return None
    r = tb[tb["ledger"] == party]
    return max(0.0, -fnum(r["closing"].iloc[0])) if len(r) else None

def fifo_trim(bills, ledger_balance):
    """Bill-wise outstanding is overstated when receipts were posted On Account (not against bills). Apply that unallocated
    credit to the oldest bills first, as Tally would on allocation. bills: [(ref, overdue_days, outstanding)], oldest first or not.
    Returns the bills still open after the credit, oldest first, and the unallocated amount applied."""
    total = sum(o for _, _, o in bills)
    gap = max(0.0, total - max(0.0, ledger_balance))
    out, left = [], gap
    for ref, od, o in sorted(bills, key=lambda x: -x[1]):
        use = min(o, left); left -= use
        if o - use > 0.5: out.append((ref, od, o - use))
    return out, gap

def fifo_open_items(postings, opening=0.0, opening_date=None):
    """Open dues of a ledger kept 'On Account' (no bill references): every debit (a demand / invoice) is a due item on its
    voucher date, every credit (receipt / adjustment) settles the oldest open item first - the same order Tally uses when
    receipts are allocated. postings: [(date, amount)] in Tally sign (negative = debit). opening: Tally sign at opening_date.
    Returns (open items [(date, amount)] oldest first, unapplied credit left over = an advance)."""
    items, credit = [], 0.0
    stream = ([(pd.Timestamp(opening_date), opening)] if opening and opening_date is not None else []) + sorted(postings, key=lambda x: x[0])
    for d, a in stream:
        if a < 0:                                   # debit: a new due, first absorbed by any advance held
            amt = -a; use = min(amt, credit); credit -= use; amt -= use
            if amt > 0.005: items.append([pd.Timestamp(d), amt])
        elif a > 0:                                 # credit: settle the oldest dues first
            left = a
            while left > 0.005 and items:
                use = min(items[0][1], left); items[0][1] -= use; left -= use
                if items[0][1] <= 0.005: items.pop(0)
            credit += left
    return [(d, round(x, 2)) for d, x in items], round(credit, 2)

def party_key(name, pattern):
    """Ledgers of one party kept separately (e.g. 'T(8)-PH4' and 'T8-PH4 (Repair Fund)') share a key from the company's
    party_key_pattern: the regex's groups joined with '-' (or the whole match when it has none), upper-cased; no pattern /
    no match = the ledger is its own party."""
    if not pattern: return name
    m = re.search(pattern, str(name), re.I)
    if not m: return name
    parts = [x for x in m.groups() if x] if m.groups() else [m.group(0)]
    return "-".join(x.strip() for x in parts).upper()

def party_amount(D, keys=None, include_optional=False):
    """Party ledger and amount per voucher (from the party line)."""
    L = D["voucher_lines"] if include_optional else D["L_live"]; lp = D["lp"]
    P = L[L["pg"].isin(["Sundry Debtors", "Sundry Creditors"])]
    if keys is not None: P = P[P["voucher_key"].isin(keys)]
    return P.groupby("voucher_key").agg(party=("ledger", "first"), party_amt=("a", "sum"), pg=("pg", "first"))

# ----------------------------------------------------------------------------- finding builder
class Findings:
    def __init__(self, cid, R):
        self.cid, self.R, self.rows, self.suppressed, self.status = cid, R, [], {}, {}
        fp = read_csv(cdir(cid, "actions", "false_positives.csv"))      # recorded via 'Not a problem' in the Action Hub
        # 'Not a problem' holds only while the finding is unchanged: a new amount means a new item, which is shown again
        amt = fp["amount"] if (not fp.empty and "amount" in fp) else pd.Series([""] * len(fp), dtype=object)
        self.fp = {r: a for r, a in zip(fp["refs"], amt)} if not fp.empty else {}
        self.fp_ids = {i: a for i, a in zip(fp["finding_id"], amt)} if not fp.empty else {}
    def sev(self, amount, risk="leakage", floor=None, bump=0):
        b = self.R["severity_model"]["bands"]; order = ["low", "medium", "high", "critical"]
        s = "critical" if amount >= b["critical"] else "high" if amount >= b["high"] else "medium" if amount >= b["medium"] else "low"
        f = floor or self.R["severity_model"]["risk_type_floor"].get(risk, "low")
        i = max(order.index(s), order.index(f)) + bump
        return order[min(i, 3)]
    def add(self, uc, title, at_stake, impact, rule_id, root, evidence, ev_status, action, refs, severity=None,
            risk="leakage", party="", item="", vouchers="", extra=None, is_demo=False, floor=None):
        U = self.R["use_cases"][uc]
        # floor: a use case may pass its own smallest amount to show (from its rules); default = global materiality floor
        if not is_demo and at_stake < (self.R["global"]["materiality_floor"] if floor is None else floor):
            self.suppressed[uc] = self.suppressed.get(uc, 0) + 1; return
        from common import config_cid   # regression copies reproduce the source company's IDs exactly (sandboxes keep their own)
        idc = config_cid(self.cid) if str(self.cid).startswith("_REGRESSION_") else self.cid
        fid = "F-" + h(idc, uc, refs, is_demo)[:10].upper()
        if refs in self.fp or fid in self.fp_ids:
            a0 = str(self.fp.get(refs, self.fp_ids.get(fid, "")) or "").strip()
            if not a0 or abs(fnum(a0) - at_stake) <= max(1.0, 0.01 * abs(at_stake)):
                self.suppressed[uc] = self.suppressed.get(uc, 0) + 1; return
        self.rows.append({"finding_id": fid, "company": self.cid, "use_case": uc, "use_case_name": U["name"],
            "severity": severity or self.sev(at_stake, risk), "title": title, "party": party, "item": item,
            "voucher_refs": vouchers, "refs": refs, "amount_at_stake": round(at_stake, 2), "expected_impact": round(impact, 2),
            "outcome_metric": self.R["outcome_mapping"]["use_case_metric"][uc], "root_cause_hypothesis": root,
            "evidence_summary": evidence, "evidence_status": ev_status, "recommended_action": action,
            "owner_role": U["owner_role"], "sla_days": U["sla_days"], "detected_on": TODAY.isoformat(), "first_seen": TODAY.isoformat(),
            "status": "New", "rule_id_triggered": rule_id, "is_demo": is_demo, "extra": (extra or "")})

def norm_ref(s):
    s = str(s or "").upper()
    s = re.sub(r"(FY)?\s*20\d\d\s*[-/]\s*\d\d", "", s)
    s = re.sub(r"\b\d\d\s*[-/]\s*\d\d\b", "", s)
    s = re.sub(r"[^A-Z0-9]", "", s)
    return s.lstrip("0")

def sim(a, b):
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio() * 100

# ----------------------------------------------------------------------------- helpers shared by UC1-UC5
ADVANCE_WORDS = re.compile(r"(?<![A-Za-z])(advance|adv\.|balance payment|bal\. payment|instal+ment|milestone|tranche|part payment|retention|"
                           r"\d{1,3}\s*%|on delivery|after installation|against delivery|progress payment)(?![A-Za-z])", re.I)
STATUTORY_WORDS = re.compile(r"\b(gst|tds|tcs|income.?tax|advance tax|pf|esi|esic|roc|professional tax|late fee|stamp)\b", re.I)

def _severity_max(*levels):
    order = ["low", "medium", "high", "critical"]
    return order[max(order.index(x) for x in levels if x in order)]

def _cap(level, cap):
    order = ["low", "medium", "high", "critical"]
    return order[min(order.index(level), order.index(cap))]

def _party_ledgers(D, group):
    return {k for k, v in D["lp"].items() if v == group}

def open_sales_orders(D):
    """Open sales-order value per customer: ordered value minus the value already invoiced against that order (Order No. on
    the invoice line, same item). Read-only, from Tally's own order / invoice item lines."""
    I = D["inventory_lines"]
    if I.empty: return {}
    so = I[I["BASETYPE"] == "Sales Order"].copy(); inv = I[I["BASETYPE"] == "Sales"].copy()
    if so.empty: return {}
    live = set(D["live"]["voucher_key"]); so = so[so["voucher_key"].isin(live)]; inv = inv[inv["voucher_key"].isin(live)]
    vno = D["live"].set_index("voucher_key")["VOUCHERNUMBER"]
    so["order_no"] = so["voucher_key"].map(vno); so["amt"] = so["amount"].map(fnum).abs()
    inv["order_no"] = inv["order_no"].fillna("").astype(str).str.replace("Not Applicable", "").str.strip(); inv["amt"] = inv["amount"].map(fnum).abs()
    done = inv[inv["order_no"] != ""].groupby(["order_no", "item"])["amt"].sum()
    so["open"] = so.apply(lambda r: max(0.0, r["amt"] - float(done.get((r["order_no"], r["item"]), 0.0))), axis=1)
    return so.groupby("PARTYLEDGERNAME")["open"].sum().round(2).to_dict()

def receivable_bills_at(D):
    """Function (party, date) -> list of (bill, due date, outstanding on that date), rebuilt from today's bill-wise
    outstanding plus every settlement (receipt / credit note / journal) allocated to the bill after that date."""
    br = D["bills_receivable"].copy()
    B = D["bill_allocations"].copy(); B = B[B["voucher_key"].isin(set(D["live"]["voucher_key"]))]
    deb = _party_ledgers(D, "Sundry Debtors")
    B = B[B["ledger"].isin(deb)]; B["a"] = B["amount"].map(fnum); B["d"] = pd.to_datetime(B["txn_date"])
    led = D["ledgers"]; ledcp = dict(zip(led["NAME"], led["BILLCREDITPERIOD"])) if "BILLCREDITPERIOD" in led else {}
    bills = {}
    for r in br.itertuples():
        bills[(r.party, str(r.bill_ref))] = {"due": pd.to_datetime(r.due_date, errors="coerce"), "now": max(0.0, fnum(r.outstanding))}
    nr = B[(B["bill_type"] == "New Ref") & (B["BASETYPE"] == "Sales")]
    for r in nr.itertuples():
        k = (r.ledger, str(r.bill_name))
        if k in bills: continue
        m = re.search(r"(\d+)\s*Day", str(r.credit_period) or "", re.I) or re.search(r"(\d+)\s*Day", str(ledcp.get(r.ledger, "") or ""), re.I)
        bills[k] = {"due": (r.d + pd.Timedelta(days=int(m.group(1)))) if m else pd.NaT, "now": 0.0}
    st = B[(B["bill_type"] == "Agst Ref") & (B["BASETYPE"] != "Sales")]
    settle = {k: g[["d", "a"]].values.tolist() for k, g in st.groupby(["ledger", "bill_name"])}
    def at(party, day):
        out = []
        for (p, b), x in bills.items():
            if p != party or pd.isna(x["due"]): continue
            o = x["now"] + sum(abs(a) for d, a in settle.get((p, b), []) if d > day)
            if o > 0.5: out.append((b, x["due"], o))
        return out
    return at

def receivable_at(D):
    """Function (party, date) -> what the customer owed at the end of that date: opening balance plus every live entry up to it."""
    L = D["L_live"]; led = D["ledgers"]
    ob = dict(zip(led["NAME"], led["BOOKS_OPENINGBALANCE"].map(fnum))) if "BOOKS_OPENINGBALANCE" in led else {}
    P = L[L["pg"] == "Sundry Debtors"].sort_values("d")
    series = {p: (g["d"].values, g["a"].cumsum().values) for p, g in P.groupby("ledger")}
    def f(party, day):
        o = ob.get(party, 0.0); d, c = series.get(party, (None, None))
        if d is None: return -o
        i = np.searchsorted(d, np.datetime64(day), side="right")
        return -(o + (c[i - 1] if i else 0.0))
    return f

# ----------------------------------------------------------------------------- use cases
def uc1(D, F):
    U = F.R["use_cases"]["UC1"]["thresholds"]; br = D["bills_receivable"].copy(); tb = D["trial_balance"]
    if br.empty and not U.get("fifo_when_not_billwise"): return "0 findings: no bill-wise receivables in the latest snapshot"
    if br.empty: br = pd.DataFrame(columns=["party", "bill_ref", "outstanding", "overdue_days", "due_basis"])
    br["o"] = br["outstanding"].map(fnum); br["od"] = br["overdue_days"].map(fnum)
    nt = br[(br["due_basis"] == "missing_credit_terms") & (br["o"] > 0)] if "due_basis" in br else br.iloc[0:0]
    F.status["UC1_missing_terms"] = {"count": int(len(nt)), "amount": round(float(nt["o"].sum()), 2), "parties": sorted(nt["party"].unique().tolist()),
                                     "message": "Missing: credit terms not in Tally - these bills are not checked for overdue until the terms are provided"}
    led = (-tb[tb["primary_group"] == "Sundry Debtors"].set_index("ledger")["closing"].map(fnum)).to_dict()   # +ve = receivable
    # DSO on net sales: sales less sales returns / credit notes in the same 90 days
    live = D["live"]; since = D["asof"] - pd.Timedelta(days=90)
    s90 = live[(live["BASETYPE"] == "Sales") & (live["d"] > since)]["amt"].sum()
    cn90 = live[(live["BASETYPE"] == "Credit Note") & (live["d"] > since)]["amt"].sum()
    net90 = s90 - cn90
    ar = sum(max(0, x) for x in led.values())
    F.status["UC1_kpi"] = {"dso_90d": round(ar / net90 * 90, 1) if net90 > 0 else None, "receivables": round(ar, 2), "sales_90d": round(s90, 2),
                           "credit_notes_90d": round(cn90, 2), "net_sales_90d": round(net90, 2)}
    # customers who are also suppliers (same ledger name or same GSTIN under Sundry Creditors): show the net position
    tbc = (tb[tb["primary_group"] == "Sundry Creditors"].set_index("ledger")["closing"].map(fnum)).to_dict()   # +ve = we owe
    L = D["ledgers"]; gst = dict(zip(L["NAME"], L["PARTYGSTIN"].fillna("").astype(str).str.strip().str.upper())) if "PARTYGSTIN" in L else {}
    cred_by_gstin = {}
    for n, b in tbc.items():
        g = gst.get(n, "")
        if g and b > 0: cred_by_gstin.setdefault(g, []).append((n, b))
    def also_supplier(party):
        hits = [(party, tbc[party])] if tbc.get(party, 0) > 0 else []
        g = gst.get(party, "")
        if g: hits += [x for x in cred_by_gstin.get(g, []) if x[0] != party]
        return hits
    min_od = U.get("min_overdue_days", 0) or 0          # per-company knob (rules sheet)
    excl = U.get("exclude_parties_regex") or ""
    for party, g in br[br["od"] > 0].groupby("party"):
        if excl and re.search(excl, party, re.I): F.suppressed["UC1"] = F.suppressed.get("UC1", 0) + 1; continue
        if g["od"].max() < min_od: F.suppressed["UC1"] = F.suppressed.get("UC1", 0) + 1; continue
        ledger_bal = led.get(party, 0.0); bill_overdue = g["o"].clip(lower=0).sum()
        if ledger_bal <= 0 and bill_overdue <= 0: continue
        verified = min(bill_overdue, max(ledger_bal, 0))
        gap = bill_overdue - verified
        g = g.sort_values("od", ascending=False)
        # receipts posted On Account settle the oldest bills first: age only what is still open after that
        allopen = br[(br["party"] == party) & (br["o"] > 0)]
        kept, _ = fifo_trim(list(zip(allopen["bill_ref"].astype(str), allopen["od"], allopen["o"])), ledger_bal)
        kept_od = [x for x in kept if x[1] > 0]
        if not kept_od:
            F.status.setdefault("UC1_allocation", []).append(f"{party}: bill-wise shows ₹{inr(bill_overdue)} overdue, but the ledger balance ₹{inr(ledger_bal)} is covered by bills not yet due once receipts posted On Account are applied")
            continue
        verified = min(verified, sum(o for *_, o in kept_od))
        mx = int(max(od for _, od, _ in kept_od))
        mx_billwise = int(g["od"].max())
        root = ("Bill-wise overdue exceeds the ledger balance by ₹" + inr(gap) + " - receipts likely posted On Account / not allocated to bills"
                if gap > 1 else "Customer has not paid bills past due date")
        sup = also_supplier(party); owe = sum(b for _, b in sup)
        net_note = (f"; also a supplier: we owe ₹{inr(owe)} ({', '.join(n for n, _ in sup)}) - net receivable ₹{inr(max(0, verified - owe))}, consider a set-off" if owe > 0 else "")
        sev = F.sev(verified, "working_capital", bump=1 if mx > 180 else 0)
        # Impact = the overdue amount verified against the ledger (a fact). No assumed recovery percentage.
        F.add("UC1", f"{party}: ₹{inr(verified)} overdue (oldest {mx} days)", verified, verified, "UC1.overdue_verified",
              root, f"{len(kept_od)} overdue bill(s) after applying receipts not matched to bills; ledger balance ₹{inr(ledger_bal)}; bill-wise overdue ₹{inr(bill_overdue)}"
              + (f" (oldest {mx_billwise} days before applying unallocated receipts)" if mx_billwise != mx else "") + f"; due basis: {g['due_basis'].iloc[0]}; as of {D['asof'].date()}" + net_note,
              "Real-Tally", "Investigate unallocated receipts, then tiered reminder per playbook", f"UC1|{party}", severity=sev,
              party=party, vouchers=", ".join(r for r, *_ in kept_od[:8]),
              extra=f"max_overdue_days={mx}; bills={len(kept_od)}; allocation_gap={round(gap,2)}; also_supplier_owed={round(owe,2)}; impact_basis=overdue verified against the ledger")
    # pooled dues ledgers (not bill-wise in Tally): the balance can't be aged per party - surface it once per ledger
    allbal = (-tb.set_index("ledger")["closing"].map(fnum)).to_dict() if not tb.empty else {}
    pooled = set(U.get("pooled_ledgers") or [])
    for pl in pooled:
        b = allbal.get(pl, 0.0)
        if b < F.R["global"]["materiality_floor"]: continue
        F.add("UC1", f"{pl}: ₹{inr(b)} dues held in a pooled ledger (not bill-wise) - cannot be aged per party", b, 0.0, "UC1.pooled_unaged",
              "Dues are posted to one pooled ledger without bill references, so who owes what and since when is not visible in Tally",
              f"Ledger '{pl}' balance ₹{inr(b)} Dr as of {D['asof'].date()}; ledger is not maintained bill-wise",
              "Real-Tally", "Get the party-wise dues statement (billing / collection system) and chase those overdue; consider maintaining the ledger bill-wise or one ledger per party",
              f"UC1|pooled|{pl}", severity=F.sev(b, "working_capital"), party=pl, extra=f"subtype=pooled_unaged; ledger={pl}; impact_basis=not estimated")
    # every other debtor with a balance but no bill-wise data: reported as Missing, never skipped silently
    withbills = set(br["party"]); floor = F.R["global"]["materiality_floor"]
    if U.get("fifo_when_not_billwise"):           # On Account books: age the ledger postings first-in-first-out instead
        withbills |= _uc1_fifo(D, F, U, led, withbills, pooled, also_supplier)
    nb = sorted((p, b) for p, b in led.items() if b >= floor and p not in withbills and p not in pooled)
    if nb:
        F.status["UC1_review"] = (f"Missing: {len(nb)} customer(s) with a balance but no bill-wise details in Tally - not aged: "
                                  + "; ".join(f"{p} ₹{inr(b)}" for p, b in nb[:15]) + (" ..." if len(nb) > 15 else ""))
    return ""

def _uc1_fifo(D, F, U, led, withbills, pooled, also_supplier):
    """UC1 for debtors with a balance but no usable bill-wise details (books kept On Account): open dues are rebuilt from
    the ledger postings first-in-first-out, due = posting date + the company's default_credit_days, and ledgers of one party
    (party_key_pattern) are netted first, so an advance on one ledger settles the dues on the other. Turned on per company
    with fifo_when_not_billwise; the finding says plainly that it is aged from postings, not from bills.
    Returns the ledgers it covered (they are not listed as Missing)."""
    tb = D["trial_balance"]; floor = F.R["global"]["materiality_floor"]
    cd = U.get("default_credit_days"); cd = int(fnum(cd)) if str(cd or "").strip() not in ("", "None") else None
    if cd is None:
        F.status["UC1_fifo"] = "Missing: fifo_when_not_billwise is on but default_credit_days is not set - On Account dues not aged"
        return set()
    pat = U.get("party_key_pattern") or ""; excl = U.get("exclude_parties_regex") or ""; min_od = U.get("min_overdue_days", 0) or 0
    edges = list(U.get("ageing_buckets") or [30, 60, 90, 180])
    cand = [p for p in led if p not in withbills and p not in pooled]
    if not cand: return set()
    tbi = tb.set_index("ledger")
    pfrom = pd.to_datetime(tbi["period_from"], errors="coerce") if "period_from" in tbi else pd.Series(dtype="datetime64[ns]")
    L = D["L_live"]; L = L[L["ledger"].isin(cand)]
    groups = {}
    for p in cand: groups.setdefault(party_key(p, pat), []).append(p)
    asof = pd.Timestamp(D["asof"]); covered = set(); n_found = 0; tot_over = 0.0
    for key, ls in sorted(groups.items()):
        net = sum(led.get(l, 0.0) for l in ls)                     # +ve = owed to us
        covered |= set(ls)
        if net < floor: continue                                    # advance on one ledger covers the dues on the other
        if excl and any(re.search(excl, l, re.I) for l in ls): F.suppressed["UC1"] = F.suppressed.get("UC1", 0) + 1; continue
        post = []; op = 0.0; opd = None
        for l in ls:
            st = pfrom.get(l, pd.NaT) if len(pfrom) else pd.NaT
            g = L[L["ledger"] == l]
            if pd.notna(st): g = g[g["d"] >= st]
            post += list(zip(g["d"], g["a"]))
            o = fnum(tbi["opening"].get(l, 0)) if "opening" in tbi else 0.0
            if o: op += o; opd = st if pd.notna(st) else (g["d"].min() if len(g) else asof)
        items, adv = fifo_open_items(post, op, opd)
        # the trial balance is the truth: trim to the net balance (oldest first), never age more than is owed
        gap = max(0.0, sum(a for _, a in items) - net); kept = []
        for d, a in items:
            use = min(a, gap); gap -= use
            if a - use > 0.5: kept.append((d, a - use))
        od = [(d, a, (asof - (d + pd.Timedelta(days=cd))).days) for d, a in kept]
        over = [(d, a, x) for d, a, x in od if x > 0]
        if not over: continue
        mx = max(x for *_, x in over)
        if mx < min_od: F.suppressed["UC1"] = F.suppressed.get("UC1", 0) + 1; continue
        amt = round(sum(a for _, a, _ in over), 2)
        bk = {}
        for _, a, x in over:
            lab = next((f"{(edges[i-1] + 1) if i else 1}-{e}" for i, e in enumerate(edges) if x <= e), f">{edges[-1]}")
            bk[lab] = bk.get(lab, 0.0) + a
        bal_txt = "; ".join(f"{l} ₹{inr(led.get(l, 0.0))} {'Dr' if led.get(l, 0.0) >= 0 else 'Cr (advance)'}" for l in ls)
        party = ls[0] if len(ls) == 1 else key
        sup = [x for l in ls for x in also_supplier(l)]; owe = sum(b for _, b in sup)
        net_note = (f"; also a supplier: we owe ₹{inr(owe)} - net receivable ₹{inr(max(0, amt - owe))}" if owe > 0 else "")
        F.add("UC1", f"{party}: ₹{inr(amt)} overdue (oldest {mx} days)", amt, amt, "UC1.overdue_fifo",
              "Dues not paid within the credit period - books are kept On Account, so dues are aged first-in-first-out from the ledger postings",
              f"Aged first-in-first-out from ledger postings (books not bill-wise): receipts set against the oldest dues first; "
              f"due = posting date + {cd} days; {len(over)} unpaid due(s); net balance ₹{inr(net)} ({bal_txt}); ageing "
              + ", ".join(f"{k} days ₹{inr(v)}" for k, v in bk.items()) + f"; as of {asof.date()}" + net_note
              + (f"; includes the opening balance, dated at the start of the books period ({pd.Timestamp(opd).date()}) - those dues may be older" if opd is not None and any(d == pd.Timestamp(opd) for d, _, _ in over) else ""),
              "Real-Tally", "Send a dues statement and tiered reminder per playbook; consider maintaining the ledger bill-wise",
              f"UC1|fifo|{key}", severity=F.sev(amt, "working_capital", bump=1 if mx > 180 else 0), party=party,
              vouchers=", ".join(ls[:4]),
              extra=f"subtype=fifo_on_account; max_overdue_days={mx}; dues={len(over)}; ledgers={len(ls)}; net_balance={round(net,2)}; "
                    f"credit_days={cd}; impact_basis=overdue aged first-in-first-out from ledger postings, capped at the net balance")
        n_found += 1; tot_over += amt
    F.status["UC1_fifo"] = {"parties": n_found, "overdue": round(tot_over, 2), "credit_days": cd, "party_key_pattern": pat,
                            "message": "On Account dues aged first-in-first-out from ledger postings (books not bill-wise)"}
    return covered

def uc2(D, F):
    U = F.R["use_cases"]["UC2"]["thresholds"]; led = D["ledgers"]; tb = D["trial_balance"]
    bal = (-tb.set_index("ledger")["closing"].map(fnum)).to_dict()
    deb = led[led["NAME"].map(D["lp"]) == "Sundry Debtors"]
    oo = open_sales_orders(D)
    excl = U.get("exclude_parties_regex") or ""
    n_lim = 0; nolimit_small = []
    for _, r in deb.iterrows():
        name = r["NAME"]
        if excl and re.search(excl, name, re.I): continue
        lim = abs(fnum(r.get("CREDITLIMIT"))); b = bal.get(name, 0.0); o = float(oo.get(name, 0.0)); exp = max(0.0, b) + o
        oo_txt = f" + open orders ₹{inr(o)}" if o else ""
        if lim > 0:
            n_lim += 1; u = exp / lim * 100
            if u >= U["warn_pct"]:
                band = "critical" if u >= U["critical_pct"] else "high" if u >= U["high_pct"] else "medium"
                over = max(0.0, exp - lim)
                if over > 0:
                    stake, title = over, f"{name}: credit limit {u:.0f}% used - ₹{inr(over)} over the limit"
                else:
                    stake, title = lim - exp, f"{name}: credit limit {u:.0f}% used - ₹{inr(lim - exp)} headroom left"
                # severity = the higher of the utilisation band and the amount over the limit; under the limit = the utilisation band
                sev = _severity_max(band, F.sev(over, "control_violation")) if over > 0 else band
                F.add("UC2", title, stake, 0.0, f"UC2.utilisation>={U['warn_pct']}%",
                      "Exposure above approved limit" if over > 0 else "Exposure close to the approved limit",
                      f"Balance ₹{inr(b)}{oo_txt} = exposure ₹{inr(exp)} vs limit ₹{inr(lim)}", "Real-Tally", "Confirm limit; hold new orders pending approval",
                      f"UC2|{name}", severity=sev, risk="control_violation", party=name, floor=0,
                      extra=f"exposure={round(exp,2)}; open_orders={round(o,2)}; limit={round(lim,2)}; over_limit={round(over,2)}; impact_basis=exposure, not a benefit")
        elif exp > U["flag_no_limit_above"]:
            F.add("UC2", f"{name}: ₹{inr(exp)} exposure with NO credit limit set", exp, 0.0, "UC2.flag_no_limit_above",
                  "Credit limit not configured in Tally - exposure is uncontrolled", f"Ledger balance ₹{inr(b)}{oo_txt}; CREDITLIMIT blank",
                  "Real-Tally", "Set a credit limit in Tally (accountant) after credit review", f"UC2|nolimit|{name}",
                  severity=F.sev(exp, "control_violation"), risk="control_violation", party=name,
                  extra=f"exposure={round(exp,2)}; open_orders={round(o,2)}; impact_basis=not estimated")
        elif exp > 0:
            nolimit_small.append((name, exp))
    F.status["UC2_kpi"] = {"customers_with_limit": n_lim, "customers": len(deb)}
    if nolimit_small:
        F.status["UC2_review"] = (f"Missing: {len(nolimit_small)} customer(s) have no credit limit in Tally (exposure below the "
                                  f"₹{inr(U['flag_no_limit_above'])} reporting level) - not checked: " + "; ".join(f"{n} ₹{inr(e)}" for n, e in sorted(nolimit_small)))
    return "" if len(deb) else "0 findings: no debtor ledgers"

def uc3(D, F):
    U = F.R["use_cases"]["UC3"]["thresholds"]
    min_amt = fnum(U.get("min_overdue_amount", 0)); look = int(fnum(U.get("lookback_days", 30)) or 30)
    sales = D["live"][D["live"]["BASETYPE"].isin(["Sales", "Delivery Note"])].copy()
    # a dispatch is a sale of goods: invoices that post only to income ledgers outside Sales Accounts (rent, commission,
    # services billed under Indirect Incomes) cannot be held at the gate and are left out
    goods = set(D["L_live"][D["L_live"]["pg"] == "Sales Accounts"]["voucher_key"])
    svc = sales[(sales["BASETYPE"] == "Sales") & ~sales["voucher_key"].isin(goods)]
    if len(svc):
        F.status["UC3_not_dispatch"] = f"{len(svc)} invoice(s) left out: they post to income ledgers outside Sales Accounts (e.g. rent or services), so there is no dispatch to hold"
    sales = sales[(sales["BASETYPE"] != "Sales") | sales["voucher_key"].isin(goods)]
    if sales.empty: return "0 findings: no sales invoices or delivery notes"
    pa = party_amount(D, set(sales["voucher_key"])); sales = sales.join(pa, on="voucher_key")
    sales["party"] = sales["party"].fillna(sales["PARTYLEDGERNAME"])
    I = D["inventory_lines"]; dnv = I[I["BASETYPE"] == "Delivery Note"].groupby("voucher_key")["amount"].apply(lambda s: s.map(fnum).abs().sum()) if not I.empty else {}
    sales["val"] = [(-fnum(p) if b == "Sales" else float(dnv.get(k, 0.0))) for p, b, k in zip(sales["party_amt"], sales["BASETYPE"], sales["voucher_key"])]
    at = receivable_bills_at(D); oo = open_sales_orders(D)
    tbal = D["trial_balance"].set_index("ledger")["closing"].map(fnum)
    bal_at = receivable_at(D)
    for party, g in sales.groupby("party"):
        hits = []
        for _, s in g.iterrows():
            # bills open on that day, less receipts the customer had paid On Account by then (applied to the oldest bills first)
            allb = [(b, (s["d"] - due).days, o) for b, due, o in at(party, s["d"])]
            kept, _ = fifo_trim(allb, bal_at(party, s["d"] - pd.Timedelta(days=1)))
            od = [(b, d_, o) for b, d_, o in kept if d_ >= U["medium_overdue_days"]]
            amt = sum(o for *_, o in od)
            if od and amt >= min_amt: hits.append((s, int(max(d_ for _, d_, _ in od)), amt))
        if not hits: continue
        bal_now = -fnum(tbal.get(party, 0))
        recent = [x for x in hits if (D["asof"] - x[0]["d"]).days <= look]
        old = [x for x in hits if (D["asof"] - x[0]["d"]).days > look]
        recent_risk = max(0, min(sum(x[0]["val"] for x in recent), bal_now)) if recent else 0.0
        for grp, lapse in ((recent, False), (old, True)):
            if not grp: continue
            val = sum(x[0]["val"] for x in grp); mx = max(x[1] for x in grp); last = grp[-1]
            at_risk = max(0, min(val, bal_now)) if not lapse else max(0, min(val, bal_now - recent_risk))
            if at_risk <= 0: continue
            band = "high" if mx >= U["high_overdue_days"] else "medium"
            o_open = float(oo.get(party, 0.0))
            if lapse:
                title = f"{party}: credit-control lapse - {len(grp)} invoice(s)/deliveries (₹{inr(val)}) made while bills were {mx}+ days overdue (more than {look} days ago)"
                sev = "medium"; refs = f"UC3|lapse|{party}"
                action = "Review why dispatches continued; tighten the credit hold rule"
            else:
                title = f"{party}: {len(grp)} new invoice(s)/deliveries (₹{inr(val)}) in the last {look} days while bills were {mx}+ days overdue"
                sev = _severity_max(band, F.sev(at_risk, "working_capital")); refs = f"UC3|{party}"
                action = "Recommend dispatch hold until overdue cleared; exception needs finance-head approval"
            F.add("UC3", title, at_risk, 0.0, f"UC3.overdue>={U['medium_overdue_days']}d" + (".lapse" if lapse else ""),
                  "Dispatches continued to a customer with long-overdue bills (no credit hold)",
                  f"Latest: {last[0]['VOUCHERTYPENAME']} {last[0]['VOUCHERNUMBER']} on {last[0]['txn_date']}; overdue on that date ₹{inr(last[2])}"
                  + (f"; open sales orders now ₹{inr(o_open)}" if o_open else ""),
                  "Real-Tally", action, refs, severity=sev, risk="working_capital", party=party,
                  vouchers=", ".join(x[0]["VOUCHERNUMBER"] for x in grp[-6:]),
                  extra=f"subtype={'lapse' if lapse else 'hold'}; open_orders={round(o_open,2)}; overdue_at_dispatch={round(last[2],2)}; impact_basis=not estimated")
    return ""

def uc4(D, F):
    U = F.R["use_cases"]["UC4"]["thresholds"]; v = D["vouchers"].copy()
    v = v[v["ISCANCELLED"] != "Yes"]
    pa = party_amount(D, include_optional=True); v = v.join(pa, on="voucher_key")
    n = 0; review = []
    # (a) documents: same party + same normalised ref, or same party + amount within the window
    #     (purchase / sales invoices, supplier debit notes and our credit notes; journals only on an exact reference + amount)
    for base in ("Purchase", "Sales", "Debit Note", "Credit Note", "Journal"):
        inv = v[(v["BASETYPE"] == base) & v["party"].notna()].copy()
        if inv.empty: continue
        inv["nref"] = inv.apply(lambda r: norm_ref(r["REFERENCE"] or r["VOUCHERNUMBER"]), axis=1)
        amt_count = inv.groupby(["party", inv["amt"].round(2)]).size().to_dict()   # recurring fixed amounts (weekly / monthly bills)
        seen = set()
        for party, g in inv.groupby("party"):
            g = g.sort_values("d"); rows = g.to_dict("records")
            for i in range(len(rows)):
                for j in range(i + 1, len(rows)):
                    a, b = rows[i], rows[j]
                    days = (b["d"] - a["d"]).days
                    if days > max(U["invoice_amount_window_days"], 60): break
                    same_amt = abs(a["amt"] - b["amt"]) <= max(0.5, a["amt"] * U["amount_tolerance_pct"] / 100) and a["amt"] > 0
                    if not same_amt: continue      # every rule below needs the same amount (near_amt implies same_amt): skip early (speed only)
                    exact = a["nref"] and a["nref"] == b["nref"] and norm_ref(a["REFERENCE"]) != ""
                    fuzzy = lambda: a["nref"] and b["nref"] and sim(a["nref"], b["nref"]) >= U["ref_similarity_pct"]   # evaluated only when needed
                    near_amt = a["amt"] > 0 and round(a["amt"], 2) == round(b["amt"], 2)
                    same_vno = a["VOUCHERNUMBER"] and norm_ref(a["VOUCHERNUMBER"]) == norm_ref(b["VOUCHERNUMBER"])
                    rw = U.get("exact_ref_window_days", 21)
                    if base == "Journal":
                        if not (exact and near_amt and days <= rw): continue
                    elif not ((exact and near_amt and days <= rw) or (same_vno and near_amt) or
                              (same_amt and days <= U["invoice_amount_window_days"] and (not a["nref"] or not b["nref"] or fuzzy()))): continue
                    # a fixed amount the party bills again and again (3+ times) without a matching reference is a recurring bill, not a duplicate
                    if not exact and not same_vno and amt_count.get((party, round(a["amt"], 2)), 0) >= 3:
                        F.status.setdefault("UC4_suppressed", []).append(f"{party} {a['VOUCHERNUMBER']}/{b['VOUCHERNUMBER']}: recurring fixed amount ₹{inr(a['amt'])}"); continue
                    key = tuple(sorted([a["voucher_key"], b["voucher_key"]]))
                    if key in seen: continue
                    seen.add(key)
                    if U.get("invoice_distinct_narration_clears") and not exact:
                        na_, nb_ = re.sub(r"\s+", " ", str(a.get("NARRATION", ""))).strip().lower(), re.sub(r"\s+", " ", str(b.get("NARRATION", ""))).strip().lower()
                        if na_ and nb_ and sim(na_, nb_) < 90:
                            F.status.setdefault("UC4_suppressed", []).append(f"{party} {a['VOUCHERNUMBER']}/{b['VOUCHERNUMBER']}: different narrations ('{na_[:50]}' vs '{nb_[:50]}')"); continue
                    opt = "Yes" in (a["ISOPTIONAL"], b["ISOPTIONAL"])
                    why = "same reference" if exact else "same amount within %d days" % days if same_amt else "similar reference"
                    label = {"Purchase": "purchase invoice", "Sales": "sales invoice", "Debit Note": "debit note", "Credit Note": "credit note", "Journal": "journal"}[base]
                    if opt:
                        if a["ISOPTIONAL"] == "Yes" and b["ISOPTIONAL"] == "Yes": continue
                        dr, po = (a, b) if a["ISOPTIONAL"] == "Yes" else (b, a)
                        F.add("UC4", f"Draft (optional) {label} left in Tally: {party} {dr['VOUCHERNUMBER']} repeats posted {po['VOUCHERNUMBER']}",
                              0.0, 0.0, "UC4.invoice.optional_draft",
                              "An optional voucher does not post to the books; the document is booked once. The draft should be deleted so it is not posted by mistake",
                              f"{dr['txn_date']} {dr['VOUCHERTYPENAME']} {dr['VOUCHERNUMBER']} (optional, not posted) ₹{inr(dr['amt'])} | {po['txn_date']} {po['VOUCHERTYPENAME']} {po['VOUCHERNUMBER']} (posted) ₹{inr(po['amt'])}; match: {why}",
                              "Real-Tally", "Delete or cancel the optional draft in Tally (housekeeping) - nothing to recover",
                              f"UC4|optdraft|{key}", severity="low", risk="control_violation", party=party, vouchers=f"{dr['VOUCHERNUMBER']}, {po['VOUCHERNUMBER']}",
                              extra=f"subtype=optional_draft; optional_voucher=True; keys={dr['voucher_key']}|{po['voucher_key']}; impact_basis=no money involved", floor=0)
                        n += 1; continue
                    F.add("UC4", f"Possible duplicate {label}: {party} ({a['VOUCHERNUMBER']} / {b['VOUCHERNUMBER']})",
                          min(a["amt"], b["amt"]), 0.0, f"UC4.invoice.{why.split()[0]}",
                          ("One of the pair is an OPTIONAL voucher - may be a draft never cleared" if opt else
                           "Same document booked twice or split shipment billed with the same reference"),
                          f"{a['txn_date']} {a['VOUCHERTYPENAME']} {a['VOUCHERNUMBER']} ref '{a['REFERENCE']}' ₹{inr(a['amt'])} | {b['txn_date']} {b['VOUCHERTYPENAME']} {b['VOUCHERNUMBER']} ref '{b['REFERENCE']}' ₹{inr(b['amt'])}; match: {why}",
                          "Real-Tally", "Compare both documents with party statement; reverse/obtain credit if duplicate",
                          f"UC4|inv|{key}", risk="leakage", party=party, vouchers=f"{a['VOUCHERNUMBER']}, {b['VOUCHERNUMBER']}",
                          extra=f"optional_voucher={opt}; keys={a['voucher_key']}|{b['voucher_key']}; impact_basis=not estimated until confirmed")
                    n += 1
    # (a2) the same supplier invoice booked under two different supplier ledgers (duplicate vendor masters)
    pur = v[(v["BASETYPE"] == "Purchase") & v["party"].notna()].copy()
    if not pur.empty:
        pur["nref"] = pur["REFERENCE"].map(norm_ref)
        for (nref, amt), g in pur[pur["nref"] != ""].groupby(["nref", pur["amt"].round(2)]):
            if g["party"].nunique() < 2 or amt <= 0: continue
            g = g.sort_values("d"); a, b = g.iloc[0], g.iloc[1]
            F.add("UC4", f"Same supplier invoice booked under two ledgers: {a['party']} / {b['party']} (ref {a['REFERENCE']})", amt, 0.0, "UC4.invoice.cross_ledger",
                  "The same bill is booked against two supplier ledgers (likely duplicate vendor masters)",
                  f"{a['txn_date']} {a['VOUCHERNUMBER']} ({a['party']}) | {b['txn_date']} {b['VOUCHERNUMBER']} ({b['party']}); same reference and amount ₹{inr(amt)}",
                  "Real-Tally", "Confirm with the supplier statement; reverse the duplicate and merge the ledgers", f"UC4|xled|{a['voucher_key']}|{b['voucher_key']}",
                  risk="leakage", party=str(a["party"]), vouchers=f"{a['VOUCHERNUMBER']}, {b['VOUCHERNUMBER']}",
                  extra=f"keys={a['voucher_key']}|{b['voucher_key']}; impact_basis=not estimated until confirmed")
    L0 = D["ledgers"]
    if "PARTYGSTIN" in L0:
        sup = L0[L0["NAME"].map(D["lp"]).isin(["Sundry Creditors", "Sundry Debtors"])].copy(); sup["g"] = sup["PARTYGSTIN"].fillna("").astype(str).str.strip().str.upper()
        for g_, grp in sup[sup["g"].str.len() == 15].groupby("g"):
            if grp["NAME"].map(D["lp"]).nunique() == 1 and len(grp) > 1:
                review.append(f"{len(grp)} ledgers share GSTIN {g_}: {', '.join(grp['NAME'])} (possible duplicate masters)")
    # (b) payments: same UTR / reference in narration, or same payee + same amount within N days
    pay = v[v["BASETYPE"] == "Payment"].copy()
    L = D["L_live"]; nonbank = L[~L["pg"].isin(["Bank Accounts", "Cash-in-Hand"])]
    payee = nonbank.groupby("voucher_key")["ledger"].first(); pay["payee"] = pay["voucher_key"].map(payee).fillna("")
    cashv = set(L[L["pg"] == "Cash-in-Hand"]["voucher_key"]); pay["cash"] = pay["voucher_key"].isin(cashv)
    pay["utr"] = pay["NARRATION"].str.extract(r"(?:UTR|UTR NO\.?)\s*([A-Z0-9]{10,})", flags=re.I)[0].fillna("")
    pay["inr"] = pay["NARRATION"].str.extract(r"INR\s*([\d,]+(?:\.\d+)?)", flags=re.I)[0].fillna("").map(fnum)
    for utr, g in pay[pay["utr"] != ""].groupby("utr"):
        if len(g) < 2: continue
        transfer = g["inr"].max()
        if transfer < 100: transfer = 0
        same = g[(g["amt"] - transfer).abs() < 1] if transfer else g[g["amt"] == g["amt"].mode().iloc[0]]
        if len(same) < 2: continue
        g = same; stake = same["amt"].iloc[0] * (len(same) - 1)
        a = g.iloc[0]
        F.add("UC4", f"UTR ..{utr[-6:]}: one bank transfer of ₹{inr(a['amt'])} booked {len(g)}x - {a['payee']}",
              stake, 0.0, "UC4.payment.same_utr_excess", "Either the transfer is booked more than once, or the bank narration was copied onto other entries (then the narration is wrong) - check the bank statement",
              "; ".join(f"{r.txn_date} #{r.VOUCHERNUMBER} ₹{inr(r.amt)}" for r in g.head(6).itertuples()) + f"; bank narration amount ₹{inr(transfer)}",
              "Real-Tally", "Match to bank statement; accountant reverses the extra entry; reconcile vendor ledger",
              f"UC4|utr|{utr}", risk="leakage", party=a["payee"], vouchers=", ".join(g["VOUCHERNUMBER"].head(8)), extra=f"utr={utr}; keys=" + "|".join(g["voucher_key"]) + "; impact_basis=not estimated until confirmed")
    # (b2) cash paid to one person in one day above the limit u/s 40A(3) - one finding per payee and day (not pairs)
    climit = fnum(U.get("cash_limit_per_day", 10000)) or 10000
    parties = {k for k, g_ in D["lp"].items() if g_ in ("Sundry Creditors", "Sundry Debtors")}
    cash = pay[pay["cash"] & pay["payee"].isin(parties)]          # a payment to a person / firm (not a petty-cash expense head)
    incash = set()
    for (payee_, day), g in cash.groupby(["payee", "txn_date"]):
        tot = g["amt"].sum()
        if len(g) >= 1 and tot > climit:
            incash |= set(g["voucher_key"])
            F.add("UC4", f"Cash paid to {payee_}: ₹{inr(tot)} on {day} in {len(g)} payment(s) - above the ₹{inr(climit)} per-day cash limit u/s 40A(3)",
                  tot, 0.0, "UC4.payment.cash_limit_40A3", "Cash payments to one person in a day above the limit are disallowed as an expense (s.40A(3)); splitting them does not help",
                  "; ".join(f"#{r.VOUCHERNUMBER} ₹{inr(r.amt)}" for r in g.itertuples()), "Real-Tally",
                  "Pay by account-payee cheque / bank transfer; tax team to review the disallowance", f"UC4|cash40a3|{payee_}|{day}",
                  risk="control_violation", party=payee_, vouchers=", ".join(g["VOUCHERNUMBER"]), floor=0,
                  extra=f"subtype=cash_40a3; keys=" + "|".join(g["voucher_key"]) + "; impact_basis=not estimated (tax effect depends on the rate)")
    seen = set()
    loanish = {k for k, v_ in D["lp"].items() if v_ in ("Loans (Liability)", "Secured Loans", "Unsecured Loans", "Capital Account", "Duties & Taxes")}
    rec_min = U.get("payment_recurring_min_count", 0) or 0
    same_bill_days = int(U.get("payment_same_bill_window_days", 60) or 0)
    amt_check = bool(U.get("payment_same_amount_check", True))
    amt_days = int(U.get("payment_window_days", 3) or 0)
    Ball = D["bill_allocations"]; Ball = Ball[Ball["voucher_key"].isin(set(D["live"]["voucher_key"]))].copy(); Ball["a"] = Ball["amount"].map(fnum)
    Bp = Ball[Ball["bill_type"] == "Agst Ref"] if not Ball.empty else Ball
    vbills = Bp.groupby("voucher_key")["bill_name"].apply(lambda s: frozenset(x for x in s if x)) if not Bp.empty else {}
    bill_amt = Ball[(Ball["bill_type"] == "New Ref") & ~Ball["BASETYPE"].isin(["Payment", "Receipt"])].groupby(["ledger", "bill_name"])["a"].sum().abs().to_dict() if not Ball.empty else {}
    BR = D.get("bills_raw", pd.DataFrame())
    if not BR.empty and {"NAME", "PARENT", "OPENINGBALANCE"} <= set(BR.columns):   # opening bills: raised before the data period
        for r in BR.itertuples():
            ob_ = abs(fnum(r.OPENINGBALANCE))
            if ob_ and str(r.NAME) != "On Account": bill_amt[(r.PARENT, str(r.NAME))] = bill_amt.get((r.PARENT, str(r.NAME)), 0.0) + ob_
    bill_paid = Bp[Bp["BASETYPE"] == "Payment"].groupby(["ledger", "bill_name"])["a"].sum().abs().to_dict() if not Bp.empty else {}
    rev = U.get("payment_reversal_clears", False)
    rcp = v[v["BASETYPE"] == "Receipt"].copy()
    if rev and not rcp.empty:
        rcp["payer"] = rcp["voucher_key"].map(payee).fillna("")
        rcp_by = {k: g[["d", "amt", "VOUCHERNUMBER", "txn_date"]].to_dict("records") for k, g in rcp.groupby("payer")}
    else: rcp_by = {}
    def bills_of(r):
        nb = set(m.upper() for m in re.findall(r"bill\s*(?:no)?\s*[.:>]*\s*([A-Z0-9][A-Z0-9/\-]{1,})", str(r["NARRATION"]), flags=re.I)
                 if re.search(r"\d", m))      # a bill number has a digit ("bill CHEQUE" / "bill COMMISSION" in a narration is not one)
        return set(vbills.get(r["voucher_key"], frozenset())) | nb if len(vbills) else nb
    sup_ = F.status.setdefault("UC4_suppressed", [])
    clusters = {}   # weaker same-amount flags grouped: one finding per payee + amount + run of payments
    sbill = {}      # payments against the same bill grouped: one finding per payee + bill (never one per pair of payments)
    for payee_, g in pay[(pay["payee"] != "") & (pay["utr"] == "") & ~pay["payee"].isin(loanish) & ~pay["voucher_key"].isin(incash)].groupby("payee"):
        cnt = g["amt"].round(0).value_counts().to_dict()
        g = g.sort_values("d").to_dict("records")
        for i in range(len(g)):
            for j in range(i + 1, len(g)):
                a, b = g[i], g[j]
                days = (b["d"] - a["d"]).days
                if days > max(amt_days if amt_check else 0, same_bill_days): break
                if not (a["amt"] > 0 and round(a["amt"], 2) == round(b["amt"], 2)): continue
                ba, bb = bills_of(a), bills_of(b)
                same_bill = bool(ba and bb and (ba & bb))
                if same_bill:
                    if days > same_bill_days: continue
                    # paid twice only if the total paid against the bill is more than the bill itself (advance + balance is not a duplicate)
                    common = sorted(ba & bb)
                    billv = sum(bill_amt.get((payee_, x), 0.0) for x in common); paidv = sum(bill_paid.get((payee_, x), 0.0) for x in common)
                    if billv and paidv <= billv + 1:
                        sup_.append(f"{payee_} ₹{inr(a['amt'])} {a['txn_date']}/{b['txn_date']}: bill {', '.join(common)} ₹{inr(billv)}, total paid ₹{inr(paidv)} - instalments, not a duplicate"); continue
                    if not billv and (ADVANCE_WORDS.search(str(a["NARRATION"])) or ADVANCE_WORDS.search(str(b["NARRATION"]))):
                        sup_.append(f"{payee_} ₹{inr(a['amt'])} {a['txn_date']}/{b['txn_date']}: narration says advance / balance / instalment"); continue
                else:
                    if ba and bb:
                        sup_.append(f"{payee_} ₹{inr(a['amt'])} {a['txn_date']}/{b['txn_date']}: different bills {sorted(ba)} vs {sorted(bb)}"); continue
                    if not amt_check or days > amt_days: continue
                    if ADVANCE_WORDS.search(str(a["NARRATION"])) and ADVANCE_WORDS.search(str(b["NARRATION"])):
                        sup_.append(f"{payee_} ₹{inr(a['amt'])} {a['txn_date']}/{b['txn_date']}: narrations say advance / balance / instalment"); continue
                rv = next((x for x in rcp_by.get(payee_, []) if abs(x["amt"] - a["amt"]) < 1 and a["d"] <= x["d"] <= b["d"] + pd.Timedelta(days=30)), None) if rev else None
                if rv:
                    sup_.append(f"{payee_} ₹{inr(a['amt'])} {a['txn_date']}/{b['txn_date']}: first payment reversed by receipt #{rv['VOUCHERNUMBER']} on {rv['txn_date']} (bounced / cancelled cheque)"); continue
                if rec_min and not same_bill and days > 0 and cnt.get(round(a["amt"], 0), 0) >= rec_min:
                    sup_.append(f"{payee_} ₹{inr(a['amt'])} {a['txn_date']}/{b['txn_date']}: recurring fixed amount ({cnt.get(round(a['amt'],0))} payments)"); continue
                k = (a["voucher_key"], b["voucher_key"])
                if k in seen: continue
                seen.add(k)
                if same_bill:
                    ck = (payee_, tuple(sorted(ba & bb))); c = sbill.setdefault(ck, {"rows": {}, "maxdays": 0})
                    c["rows"][a["voucher_key"]] = a; c["rows"][b["voucher_key"]] = b; c["maxdays"] = max(c["maxdays"], days)
                else:
                    ck = (payee_, round(a["amt"], 2)); c = clusters.setdefault(ck, {"rows": {}, "maxdays": 0})
                    c["rows"][a["voucher_key"]] = a; c["rows"][b["voucher_key"]] = b; c["maxdays"] = max(c["maxdays"], days)
    parties_ = {k for k, g_ in D["lp"].items() if g_ in ("Sundry Creditors", "Sundry Debtors")}
    for (payee_, common), c in sbill.items():
        rows = sorted(c["rows"].values(), key=lambda r: r["d"]); n_ = len(rows)
        if payee_ not in parties_:      # bill references on an expense / bank ledger are not bills of a party
            sup_.append(f"{payee_}: {n_} payments with the same reference {', '.join(common)} - not a party ledger, so not a bill"); continue
        billv = sum(bill_amt.get((payee_, x), 0.0) for x in common); paidv = sum(bill_paid.get((payee_, x), 0.0) for x in common)
        adv = party_advance(D, payee_)
        # money is lost only if the party now holds more of ours than it should: a debit (advance) balance on its ledger
        if adv is not None and adv <= 1:
            sup_.append(f"{payee_}: {n_} payments against bill {', '.join(common)}" + (f" (₹{inr(paidv)} paid vs bill ₹{inr(billv)})" if billv else "")
                        + " - the ledger shows nothing paid in excess (nil or credit balance): instalments or a bill-wise allocation mismatch, not a duplicate"); continue
        excess = (paidv - billv) if billv else rows[0]["amt"] * (n_ - 1)
        if billv and excess <= 1: continue
        stake = min(excess, adv) if adv is not None else excess
        F.add("UC4", (f"Paid more than the bill: {payee_} - ₹{inr(paidv)} paid against bill {', '.join(common)} of ₹{inr(billv)}" if billv
                      else f"Possible double payment: {payee_} - {n_} payments of ₹{inr(rows[0]['amt'])} against bill {', '.join(common)}"),
              stake, stake if billv else 0.0, "UC4.payment.same_bill", "The same bill appears to have been paid more than once",
              "; ".join(f"{r['txn_date']} #{r['VOUCHERNUMBER']} ₹{inr(r['amt'])}" for r in rows[:8]) + (" …" if n_ > 8 else "")
              + (f"; bill ₹{inr(billv)}, total paid ₹{inr(paidv)}" if billv else "; bill amount not in the data")
              + (f"; ledger shows ₹{inr(adv)} paid in advance to the party" if adv else ""),
              "Real-Tally", "Check the payments against the supplier's statement; recover the excess or adjust it against the next bill",
              f"UC4|paybill|{payee_}|{'|'.join(common)}", party=payee_, vouchers=", ".join(r["VOUCHERNUMBER"] for r in rows[:8]),
              extra="keys=" + "|".join(r["voucher_key"] for r in rows) + f"; payments={n_}; advance={round(adv or 0, 2)}; impact_basis=" + ("paid above the bill amount" if billv else "not estimated until confirmed"))
    for (payee_, amt), c in clusters.items():
        rows = sorted(c["rows"].values(), key=lambda r: r["d"]); n_ = len(rows); stake = amt * (n_ - 1)
        if payee_ in parties_:
            adv = party_advance(D, payee_)
            if adv is not None and adv <= 1:
                sup_.append(f"{payee_}: {n_} payments of ₹{inr(amt)} close together - the ledger shows nothing paid in excess (nil or credit balance)"); continue
            if adv is not None: stake = min(stake, adv)
        sev_ = _cap(F.sev(stake, "leakage"), "medium")
        F.add("UC4", f"Possible duplicate, please verify: {payee_} - {n_} payments of ₹{inr(amt)} within {c['maxdays']} days (no bill reference)", stake, 0.0,
              "UC4.payment.same_amount_window", "Same amount paid to the same payee repeatedly in a short window, with no bill reference - please verify",
              "; ".join(f"{r['txn_date']} #{r['VOUCHERNUMBER']}" for r in rows[:8]) + "; no bill reference", "Real-Tally",
              "Match the payments to vendor bills / statement; recover if duplicate", f"UC4|paycluster|{payee_}|{amt}|{rows[0]['voucher_key']}", party=payee_, severity=sev_,
              vouchers=", ".join(r["VOUCHERNUMBER"] for r in rows[:8]), extra="keys=" + "|".join(r["voucher_key"] for r in rows) + "; impact_basis=not estimated until confirmed")
    if review: F.status["UC4_review"] = " · ".join(review[:10])
    return ""

def uc5(D, F):
    U = F.R["use_cases"]["UC5"]["thresholds"]; B = D["bill_allocations"].copy(); live = set(D["live"]["voucher_key"])
    B = B[B["voucher_key"].isin(live)]; B["a"] = B["amount"].map(fnum); B["d"] = pd.to_datetime(B["txn_date"])
    B["pg"] = B["ledger"].map(D["lp"])
    cr = B[B["pg"] == "Sundry Creditors"]
    nr = cr[(cr["bill_type"] == "New Ref") & (cr["BASETYPE"].isin(["Purchase", "Journal"]))][["ledger", "bill_name", "d", "credit_period", "voucher_key"]].rename(columns={"d": "bd", "credit_period": "cp", "voucher_key": "bill_vk"})
    pays = cr[(cr["bill_type"] == "Agst Ref") & (cr["BASETYPE"] == "Payment")].merge(nr, on=["ledger", "bill_name"], how="inner")
    # a bill name reused by the supplier: take the latest bill dated on or before the payment
    pays = pays[pays["bd"] <= pays["d"]].sort_values("bd").groupby(["voucher_key", "ledger", "bill_name"], as_index=False).last() if not pays.empty else pays
    if pays.empty: return "0 findings: no payments allocated against purchase bills (bill-wise Agst Ref)"
    _u = F.R["global"].get("fallback_credit_days_suppliers")
    user_days = int(_u) if str(_u or "").strip().isdigit() else None
    Lg = D["ledgers"]
    ledcp = dict(zip(Lg["NAME"], Lg["BILLCREDITPERIOD"])) if (not Lg.empty and "BILLCREDITPERIOD" in Lg) else {}
    def due(r):
        m = re.search(r"(\d+)\s*Day", str(r["cp"]), re.I)
        if m: return r["bd"] + pd.Timedelta(days=int(m.group(1))), "tally_terms"
        m = re.search(r"(\d+)\s*Day", str(ledcp.get(r["ledger"], "") or ""), re.I)
        if m: return r["bd"] + pd.Timedelta(days=int(m.group(1))), "tally_ledger_terms"
        if user_days is not None: return r["bd"] + pd.Timedelta(days=user_days), "user_rules_sheet"
        return pd.NaT, "missing_terms"
    dd = pays.apply(due, axis=1, result_type="expand")
    pays["due"], pays["basis"] = pd.to_datetime(dd[0], errors="coerce"), dd[1]
    pays["early"] = (pays["due"] - pays["d"]).dt.days
    missing_terms = sorted(pays.loc[pays["basis"] == "missing_terms", "ledger"].unique())
    F.status["UC5_missing_terms"] = {"count": int((pays["basis"] == "missing_terms").sum()), "parties": missing_terms,
                                     "message": "Missing: credit terms not in Tally - early / late payment checks skipped for these bills"}
    narr = D["vouchers"].set_index("voucher_key")["NARRATION"].fillna("").astype(str)
    fa = {k for k, g in D["lp"].items() if g == "Fixed Assets"}
    capital = set(D["L_live"][D["L_live"]["ledger"].isin(fa)]["voucher_key"])
    pays["agreed"] = pays["voucher_key"].map(narr).fillna("").map(lambda s: bool(ADVANCE_WORDS.search(s))) | pays["bill_vk"].isin(capital)
    sk = pays[(pays["early"] > U["early_days"]) & pays["agreed"]]
    if len(sk): F.status["UC5_note"] = f"{len(sk)} early payment(s) not flagged: advance / milestone / capital purchase paid as agreed (" + ", ".join(sorted(sk["ledger"].unique())[:6]) + ")"
    e = pays[(pays["early"] > U["early_days"]) & ~pays["agreed"]].copy(); e["amtp"] = e["a"].abs()
    if U.get("early_exclude_parties_regex"):
        e = e[~e["ledger"].str.contains(U["early_exclude_parties_regex"], case=False, regex=True)]
    for vend, g in e.groupby("ledger"):
        paid_early = g["amtp"].sum()
        basis = ("Tally credit terms" if (g["basis"] == "tally_terms").all() else "Tally credit terms (party ledger default where the bill has none)"
                 if g["basis"].isin(["tally_terms", "tally_ledger_terms"]).all() else "credit days from your rules sheet (Tally has none) for some bills")
        F.add("UC5", f"{vend}: {len(g)} bill(s) paid {g['early'].min():.0f}-{g['early'].max():.0f} days before the due date",
              paid_early, 0.0, f"UC5.early>{U['early_days']}d", "Paid before the due date",
              f"₹{inr(paid_early)} paid early; due date from {basis}; threshold {U['early_days']} days (rules sheet)",
              "Real-Tally" if basis.startswith("Tally") else "Real-Tally (credit days from your rules sheet)", "Paid early. Consider asking the supplier for a discount.",
              f"UC5|{vend}", party=vend, risk="working_capital", severity=_cap(F.sev(paid_early, "working_capital"), "medium"),
              extra=f"subtype=early; paid_early_value={round(paid_early,2)}; min_early_days={g['early'].min():.0f}; max_early_days={g['early'].max():.0f}; " +
                    "rows=" + "|".join(f"{r.bill_name}~{r.bd.date()}~{r.due.date()}~{r.d.date()}~{round(r.amtp,2)}~{int(r.early)}" for r in g.sort_values('d').tail(10).itertuples()))
    # (a2) paid late: payment made after the due date (by more than the grace days on the rules sheet)
    grace = int(fnum(U.get("late_days", 0)) or 0)
    lt = pays[(pays["early"] < -grace) & ~pays["agreed"]].copy(); lt["amtp"] = lt["a"].abs(); lt["late"] = -lt["early"]
    for vend, g in lt.groupby("ledger"):
        amt = g["amtp"].sum()
        F.add("UC5", f"{vend}: {len(g)} bill(s) paid {g['late'].min():.0f}-{g['late'].max():.0f} days after the due date", amt, 0.0, f"UC5.late>{grace}d",
              "Paid after the due date (supplier may charge interest; relationship / supply risk)", f"₹{inr(amt)} paid late; due dates from Tally credit terms",
              "Real-Tally", "Align the payment run to due dates", f"UC5|late|{vend}", party=vend, risk="working_capital", severity=_cap(F.sev(amt, "working_capital"), "medium"),
              extra=f"subtype=late; " + "rows=" + "|".join(f"{r.bill_name}~{r.bd.date()}~{r.due.date()}~{r.d.date()}~{round(r.amtp,2)}~{int(r.late)}" for r in g.sort_values('d').tail(10).itertuples()))
    F.status["UC5_kpi"] = {"payments_checked": len(pays), "with_tally_terms": int(pays["basis"].isin(["tally_terms", "tally_ledger_terms"]).sum()),
                           "paid_late": int(len(lt))}
    # (a3) MSME suppliers - s.43B(h): dues to micro / small enterprises unpaid beyond 45 days (15 days without a written agreement)
    # A company that switches on UC18 (MSME payments, scripts/usecases/uc18_msme_payments.py) sets UC5 > msme_in_uc18: true;
    # the MSME check then runs there only. Every other company keeps it here, unchanged.
    if U.get("msme_in_uc18"):
        pass
    else:
        msme_col = next((c for c in D["ledgers"].columns if re.search(r"MSME|UDYAM", c, re.I)), None)
        listed = U.get("msme_suppliers")
        names = set()
        if msme_col: names = set(D["ledgers"].loc[D["ledgers"][msme_col].fillna("").astype(str).str.strip().str.match(r"(?i)(micro|small|yes|true|udyam)"), "NAME"])
        if listed: names |= set(listed) if isinstance(listed, list) else {x.strip() for x in str(listed).split("|") if x.strip()}
        if not names:
            F.status["UC5_review"] = ("Missing: MSME (micro / small) status of suppliers is not in Tally and not listed on the rules sheet "
                                      "(UC5 msme_suppliers) - the 45-day rule u/s 43B(h) is not checked")
        else:
            bp = D["bills_payable"].copy()
            if not bp.empty:
                bp["o"] = bp["outstanding"].map(fnum); bp["bd"] = pd.to_datetime(bp["bill_date"], errors="coerce")
                bp = bp[bp["party"].isin(names) & (bp["o"] > 0)]
                bp["age"] = (D["asof"] - bp["bd"]).dt.days
                for vend, g in bp[bp["age"] > 45].groupby("party"):
                    amt = g["o"].sum()
                    F.add("UC5", f"{vend} (MSME): ₹{inr(amt)} unpaid beyond 45 days - disallowed u/s 43B(h) if unpaid at year end", amt, 0.0, "UC5.msme_43Bh",
                          "Dues to a micro / small enterprise past the 45-day limit", f"{len(g)} bill(s), oldest {int(g['age'].max())} days",
                          "Real-Tally", "Pay before the limit / year end; tax team to review", f"UC5|msme|{vend}", party=vend, risk="control_violation",
                          extra="subtype=msme; rows=" + "|".join(f"{r.bill_ref}~{r.bill_date}~{r.due_date}~-~{round(r.o,2)}~{int(r.age)}" for r in g.itertuples()))
    # (b) Penalties, late fees and interest on late payment - statutory and supplier items reported separately
    L = D["L_live"]; chosen = U.get("penalty_ledgers")
    if chosen is None or (isinstance(chosen, str) and not chosen.strip()):
        F.status["UC5_review"] = (F.status.get("UC5_review", "") + " · " if F.status.get("UC5_review") else "") + \
            "Missing: the penalty / late-fee / interest-on-late-payment ledgers have not been reviewed yet - FlowIQ picks them from your Tally ledger names at the next run"
        return ""
    names = set(chosen) if isinstance(chosen, list) else {x.strip() for x in str(chosen).split("|") if x.strip()}
    pen = L[L["ledger"].isin(names) & (L["a"] < 0)]
    pen = pen[pen["d"] >= D["asof"] - pd.Timedelta(days=365)]
    for kind, part in (("statutory", pen[pen["ledger"].map(lambda x: bool(STATUTORY_WORDS.search(x)))]),
                       ("supplier", pen[~pen["ledger"].map(lambda x: bool(STATUTORY_WORDS.search(x)))])):
        if part.empty: continue
        amt = -part["a"].sum()
        by = part.groupby("ledger")["a"].sum().abs().sort_values(ascending=False)
        title = ("Statutory late fees and interest (GST / TDS etc.)" if kind == "statutory" else "Interest and penalties to suppliers / customers")
        F.add("UC5", f"{title}: ₹{inr(amt)} in the last 12 months", amt, amt, f"UC5.penalties.{kind}",
              "Statutory dues paid late" if kind == "statutory" else "Supplier dues paid late or penalties charged",
              "; ".join(f"{k} ₹{inr(v)}" for k, v in by.head(6).items()),
              "Real-Tally", "Set due-date alerts; finance head reviews monthly", f"UC5|penalties|{kind}" if kind == "supplier" else "UC5|penalties|statutory",
              risk="leakage", party="Statutory" if kind == "statutory" else "Suppliers / customers",
              extra=f"subtype=penalties; kind={kind}; ledgers=" + "|".join(f"{k}~{round(v,2)}" for k, v in by.items()))
    return ""

UCS = {"UC1": uc1, "UC2": uc2, "UC3": uc3, "UC4": uc4, "UC5": uc5}

def dedupe_outcomes(df, R):
    """No double counting: per party+voucher, only the first UC in precedence keeps its expected impact."""
    prec = {u: i for i, u in enumerate(R["outcome_mapping"]["precedence"])}
    df = df.copy(); df["counted_in_outcomes"] = True; df["_p"] = df["use_case"].map(prec).fillna(len(prec))
    df = df.sort_values("_p"); seen = set()
    for i, r in df.iterrows():
        ks = {(r["party"], x.strip()) for x in str(r["voucher_refs"]).split(",") if x.strip()} or {(r["party"], r["use_case"], r["finding_id"])}
        if ks & seen: df.at[i, "counted_in_outcomes"] = False
        seen |= ks
    return df.drop(columns="_p")

def run(cid):
    R = rules(cid); D = load(cid); F = Findings(cid, R)
    status = {}
    for uc, fn in UCS.items():
        if not R["use_cases"][uc].get("enabled", True): status[uc] = {"status": "disabled"}; continue
        na = (R.get("applicability") or {}).get(uc)
        if na: status[uc] = {"status": "not_applicable", "reason": str(na)}; continue   # per-company: shown as "Not applicable", not 0
        before = len(F.rows)
        try:
            note = fn(D, F) or ""
            nf = len(F.rows) - before
            status[uc] = {"status": "ok", "findings": nf, "suppressed_below_materiality": F.suppressed.get(uc, 0),
                          "note": note if nf == 0 else F.status.get(f"{uc}_note", ""), "kpi": F.status.get(f"{uc}_kpi", {})}
            mt = F.status.get(f"{uc}_missing_terms")
            if mt and mt.get("count"): status[uc]["missing"] = mt   # "Missing: credit terms not in Tally" - shown to the user, never assumed
            if F.status.get(f"{uc}_review"): status[uc]["review"] = F.status[f"{uc}_review"]   # e.g. penalty ledgers not reviewed yet
            if uc == "UC5":
                U5 = R["use_cases"]["UC5"]["thresholds"]
                status[uc]["early_days"] = U5.get("early_days")
                if U5.get("early_days_is_default", False):
                    status[uc]["assumption"] = f"Early-payment threshold {U5.get('early_days')} days is the global default (an assumption) until you confirm or set your own value in the rules sheet."
            if nf == 0 and not note:
                status[uc]["note"] = "No issues found" + (f" ({F.suppressed.get(uc, 0)} below the reporting threshold)" if F.suppressed.get(uc, 0) else "")
        except Exception as e:
            status[uc] = {"status": "error", "error": str(e), "trace": traceback.format_exc()[-800:]}
            log(f"{uc} FAILED: {e}", cid)
    # Plug-in use cases (scripts/usecases/uc*.py): each checks the data inventory first and reports what is Missing.
    try:
        import usecases as UCP, data_inventory
        try: inv = data_inventory.build(cid)
        except Exception: inv = read_json(cdir(cid, "state", "data_inventory.json"), {}) or {}
        ctx = UCP.Ctx(cid, R, inv)
        for uc, mod in UCP.discover().items():
            if uc in UCS: continue
            U = R["use_cases"].get(uc)
            if not U: status[uc] = {"status": "not_configured", "reason": f"{uc} has no block in config/rules.yaml"}; continue
            if not U.get("enabled", True): status[uc] = {"status": "disabled"}; continue
            na = (R.get("applicability") or {}).get(uc)
            if na: status[uc] = {"status": "not_applicable", "reason": str(na)}; continue
            before = len(F.rows)
            try:
                note = mod.detect(D, F, ctx) or ""
                nf = len(F.rows) - before
                st = {"status": "ok", "findings": nf, "suppressed_below_materiality": F.suppressed.get(uc, 0), "note": note, "kpi": F.status.get(f"{uc}_kpi", {}), "plugin": True}
                miss = [m for c in (inv.get("use_cases", {}).get(uc) or {}).get("checks", []) if not c.get("runnable") for m in c.get("missing", [])]
                # "missing_data" (not "missing", which UC1-UC5 use for credit terms): what this use case could not check, and why
                if F.status.get(f"{uc}_missing"): st["missing_data"] = F.status[f"{uc}_missing"]
                elif miss: st["missing_data"] = {"count": len(set(miss)), "what": "data for some checks", "detail": "Missing: " + "; ".join(sorted(set(miss)))}
                if F.status.get(f"{uc}_review"): st["review"] = F.status[f"{uc}_review"]
                if nf == 0 and not note: st["note"] = "No issues found" + (f" ({F.suppressed.get(uc, 0)} below the reporting threshold)" if F.suppressed.get(uc, 0) else "")
                status[uc] = st
            except Exception as e:
                status[uc] = {"status": "error", "error": str(e), "trace": traceback.format_exc()[-800:]}
                log(f"{uc} FAILED: {e}", cid)
    except Exception as e:
        log(f"plug-in use cases not loaded: {e}", cid)
    df = pd.DataFrame(F.rows)
    if not df.empty:
        df = dedupe_outcomes(df, R)
        prev = read_csv(cdir(cid, "findings", "findings_latest.csv"))
        if not prev.empty:
            fs = dict(zip(prev["finding_id"], prev["first_seen"])); df["first_seen"] = df["finding_id"].map(fs).fillna(df["first_seen"])
        sevw = {"critical": 4, "high": 3, "medium": 2, "low": 1}
        df["priority_score"] = (df["amount_at_stake"].astype(float).clip(lower=1).map(np.log10) * df["severity"].map(sevw)).round(2)
    write_csv(df, cdir(cid, "findings", "findings_latest.csv"))
    write_csv(df, cdir(cid, "findings", "history", f"findings_{TODAY.isoformat()}.csv"))
    write_json(cdir(cid, "findings", "uc_status.json"), {"as_of": now(), "books_as_of": str(D["asof"].date()), "use_cases": status})
    log(f"use cases: {len(df)} findings; " + ", ".join(f"{k}={v.get('findings', v.get('status'))}" for k, v in status.items()), cid)
    return df, status

if __name__ == "__main__":
    for c in ([sys.argv[1]] if len(sys.argv) > 1 else company_ids()):
        run(c)
