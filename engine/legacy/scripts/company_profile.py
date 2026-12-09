"""company_profile.py - reads a company's own Tally data and proposes, with the numbers behind each call, how UC1-UC5 apply.

  python scripts/company_profile.py run   <company_id>   measure the data, write companies/<id>/profile/profile.json + profile.md
  python scripts/company_profile.py show  <company_id>   print the summary for the owner
  python scripts/company_profile.py apply <company_id> [--accept-review] [--skip KEY,UCn] [--add KEY]   ONLY after the owner confirmed: save the proposal as the company's own rules
                                                          (config/companies/<id>/rules.yaml, previous file kept as .bak_<time>)

Every use case gets one of four outcomes:
  applicable              run with the standard rules
  applicable_with_tuning  run, with company-specific settings proposed from the data (shown one by one)
  applicable_data_missing the use case matters for this business but Tally lacks what it needs (e.g. no credit limits):
                          it stays ON and the gap itself is reported - it is never silently switched off
  not_applicable          the business does not do this (e.g. no goods are dispatched); switched off with the reason
Each proposed setting is tried on its own against today's rules on this company's data, and sorted by what it does:
  proposed     clears flags that the data shows are not problems (or brings in balances the standard rules cannot see)
  recommended, owner looks first   would clear a large flag (high severity or above): listed with the flags it clears
  optional     a stricter check that adds flags: offered, not recommended by default
  no effect    changes nothing on today's data: left out
Nothing is applied without the owner's confirmation. The engine itself never changes: the profile only writes the same company
rules file a person would write. Company-agnostic: only Tally's standard structure (primary groups, base voucher types,
bill-wise flags, credit limits, inventory lines) and plain-language group / ledger names are used - no company is named here.
"""
import datetime as dt, json, os, re, shutil, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import ROOT, cdir, fnum, rules, load_yaml, company_cfg_path, write_json, read_json, now

ENTITY_WORDS = {   # plain-language words in group and ledger names that point to a kind of business
    "association": ["member", "members", "maintenance", "cam", "corpus", "sinking fund", "society", "apartment", "flat", "residents",
                    "association", "club", "fit out", "common area"],
    "manufacturer": ["raw material", "work in progress", "wip", "factory", "manufactur", "dyeing", "stitching", "fabrication", "job work",
                     "production", "consumable", "plant & machinery", "cutting", "printing"],
    "exporter": ["export", "lut", "foreign", "usd", "shipping", "clearing & forwarding", "freight", "custom duty", "brc"],
    "trader": ["trading", "resale", "stock transfer", "goods purchased", "dealer", "distributor"],
    "services": ["professional fees", "consultancy", "service income", "fees received", "retainer", "subscription"],
}
UTILITY_WORDS = r"VIDYUT|ELECTRICITY|POWER\s+(CORP|DISTRIBUTION|LTD)|NIGAM|AUTHORITY|MUNICIPAL|NAGAR\s+(NIGAM|PALIKA)|JAL\s|WATER\s+(WORKS|SUPPLY|BOARD)|BOARD|GOVT|GOVERNMENT|DEPARTMENT|BSNL|MTNL|WASTE MANAGEMENT|INCOME TAX|GST|PROVIDENT FUND|ESIC"
STD_TERMS = [15, 30, 45, 60, 90, 120]
SOCIETY_UCS = [f"UC{i}" for i in range(55, 66)]   # housing society use cases (scripts/usecases/uc55_* .. uc65_*)

def _std(days): return min(STD_TERMS, key=lambda t: abs(t - days))

def measure(cid):
    from run_usecases import load
    D = load(cid); v = D["live"].copy(); L = D["L_live"]; lp = D["lp"]; led = D["ledgers"].set_index("NAME")
    tb = D["trial_balance"]; close = tb.set_index("ledger")["closing"].map(fnum) if not tb.empty else pd.Series(dtype=float)
    deb = [n for n, g in lp.items() if g == "Sundry Debtors"]; cre = [n for n, g in lp.items() if g == "Sundry Creditors"]
    col = lambda c: led[c] if c in led else pd.Series(dtype=str)
    S = {"vouchers": int(len(v)), "from": str(v["d"].min().date()) if len(v) else "", "to": str(v["d"].max().date()) if len(v) else "",
         "months": int(v["d"].dt.to_period("M").nunique()) if len(v) else 0}
    bt = v.groupby("BASETYPE").agg(n=("voucher_key", "count"), amt=("amt", "sum"))
    cnt = lambda t: int(bt.loc[t, "n"]) if t in bt.index else 0
    amt = lambda t: float(bt.loc[t, "amt"]) if t in bt.index else 0.0
    S["by_type"] = {k: {"count": int(r.n), "amount": round(float(r.amt), 2)} for k, r in bt.sort_values("n", ascending=False).iterrows()}
    # parties
    rec_bal = {n: -fnum(close.get(n, 0)) for n in deb}; pay_bal = {n: fnum(close.get(n, 0)) for n in cre}
    S["debtors"] = len(deb); S["creditors"] = len(cre)
    S["receivables"] = round(sum(x for x in rec_bal.values() if x > 0), 2); S["payables"] = round(sum(x for x in pay_bal.values() if x > 0), 2)
    S["limits_set"] = int(sum(1 for n in deb if abs(fnum(col("CREDITLIMIT").get(n))) > 0))
    S["debtors_billwise"] = int(sum(1 for n in deb if str(col("ISBILLWISEON").get(n)) == "Yes"))
    S["debtor_terms_set"] = int(sum(1 for n in deb if re.match(r"^\s*\d+", str(col("BILLCREDITPERIOD").get(n) or ""))))
    S["creditor_terms_set"] = int(sum(1 for n in cre if re.match(r"^\s*\d+", str(col("BILLCREDITPERIOD").get(n) or ""))))
    # sales to customers, goods vs services, dispatch documents
    pl = L[L["ledger"].isin(deb)]
    sales_keys = set(v[v["BASETYPE"] == "Sales"]["voucher_key"]); party_sales = pl[pl["voucher_key"].isin(sales_keys) & (pl["a"] < 0)]
    credit_sales = float(-party_sales["a"].sum())
    rcpt_keys = set(v[v["BASETYPE"] == "Receipt"]["voucher_key"]); collections = float(pl[pl["voucher_key"].isin(rcpt_keys) & (pl["a"] > 0)]["a"].sum())
    S["credit_sales"] = round(credit_sales, 2); S["customer_collections"] = round(collections, 2)
    S["credit_sales_to_collections"] = round(credit_sales / collections, 3) if collections else None
    I = D["inventory_lines"]; S["sales_invoices"] = len(sales_keys)
    S["sales_with_stock"] = int(I[I["voucher_key"].isin(sales_keys)]["voucher_key"].nunique()) if not I.empty else 0
    S["delivery_notes"] = cnt("Delivery Note"); S["sales_orders"] = cnt("Sales Order"); S["stock_items"] = int(len(D["stock_items"]))
    # receipts pattern and pooled ledgers (balances Tally does not hold bill by bill)
    rl = pl[pl["voucher_key"].isin(rcpt_keys)].groupby("ledger").size()
    pooled = []
    for n in deb:
        bal = rec_bal.get(n, 0)
        if bal <= 0 or S["receivables"] <= 0: continue
        bw = str(col("ISBILLWISEON").get(n)) == "Yes"
        if (not bw) and bal >= 0.02 * S["receivables"] and int(rl.get(n, 0)) >= 20:
            pooled.append({"ledger": n, "balance": round(bal, 2), "receipts": int(rl.get(n, 0))})
    S["pooled_candidates"] = sorted(pooled, key=lambda x: -x["balance"])
    # days to collect bills (receipt allocation date - bill date), bill-wise customers
    B = D["bill_allocations"].copy(); days = []
    if not B.empty:
        B["dt"] = pd.to_datetime(B["txn_date"], errors="coerce"); B["amtn"] = B["amount"].map(fnum)
        nb = B[B["ledger"].isin(deb) & (B["bill_type"] == "New Ref")].groupby(["ledger", "bill_name"])["dt"].min()
        ag = B[B["ledger"].isin(deb) & (B["bill_type"] == "Agst Ref") & (B["BASETYPE"] == "Receipt")]
        for _, r in ag.iterrows():
            bd = nb.get((r["ledger"], r["bill_name"]))
            if bd is not None and pd.notna(bd) and pd.notna(r["dt"]):
                d = (r["dt"] - bd).days
                if 0 <= d <= 365: days.append(d)
    S["collection_days_median"] = int(pd.Series(days).median()) if days else None; S["collection_samples"] = len(days)
    # payments: recurring fixed amounts, bounced / reversed, against bills, utility & government payees
    pay = v[v["BASETYPE"] == "Payment"].copy()
    py = L[L["voucher_key"].isin(set(pay["voucher_key"])) & L["ledger"].isin(cre) & (L["a"] < 0)].drop(columns=["d"]).merge(pay[["voucher_key", "d"]], on="voucher_key")
    py["amt"] = -py["a"]
    g = py.groupby(["ledger", "amt"])["d"].nunique()
    rec_payees = sorted({lgr for (lgr, a_), n in g.items() if n >= 4})
    S["recurring_payees"] = len(rec_payees); S["recurring_payee_examples"] = rec_payees[:5]
    rv = L[L["voucher_key"].isin(rcpt_keys) & L["ledger"].isin(cre) & (L["a"] > 0)].drop(columns=["d"]).merge(v[["voucher_key", "d"]], on="voucher_key")
    rev = 0
    for _, r in rv.iterrows():
        m = py[(py["ledger"] == r["ledger"]) & ((py["amt"] - r["a"]).abs() < 1) & (py["d"] <= r["d"]) & (py["d"] >= r["d"] - pd.Timedelta(days=45))]
        if len(m): rev += 1
    S["payment_reversals"] = rev
    if not B.empty:
        pb = B[B["ledger"].isin(cre) & (B["bill_type"] == "Agst Ref") & (B["BASETYPE"] == "Payment")]
        S["payments_against_bills"] = int(pb["voucher_key"].nunique())
    else: S["payments_against_bills"] = 0
    S["creditors_billwise"] = int(sum(1 for n in cre if str(col("ISBILLWISEON").get(n)) == "Yes"))
    util = sorted({n for n in cre if re.search(UTILITY_WORDS, n.upper())} | {n for n in cre if re.search(UTILITY_WORDS, str(col("PARENT").get(n) or "").upper())})
    S["utility_payees"] = util[:25]
    # same-amount invoices to the same party with different narrations (monthly fixed billing)
    inv = v[v["BASETYPE"].isin(["Sales", "Purchase"])].copy()
    inv["party"] = inv["PARTYLEDGERNAME"]; gg = inv.groupby(["party", "amt"]).agg(n=("voucher_key", "count"), nar=("NARRATION", "nunique"))
    S["recurring_invoices"] = int(((gg["n"] >= 2) & (gg["nar"] >= 2)).sum())
    # funding: does the company borrow (cost of funds = borrowing rate) or hold surplus (opportunity cost)?
    grp_parent = dict(zip(D["groups"]["NAME"], D["groups"]["PARENT"])) if "PARENT" in D["groups"] else {}
    def under(gname, target):
        seen = set()
        while gname and gname not in seen:
            if gname == target: return True
            seen.add(gname); gname = grp_parent.get(gname)
        return False
    bor = sum(max(0.0, fnum(close.get(n, 0))) for n in led.index if any(under(str(led.loc[n, "PARENT"]) if "PARENT" in led else "", t) for t in ("Bank OD A/c", "Secured Loans", "Unsecured Loans", "Loans (Liability)")))
    inv_ = sum(max(0.0, -fnum(close.get(n, 0))) for n in led.index if under(str(led.loc[n, "PARENT"]) if "PARENT" in led else "", "Investments"))
    bank = sum(max(0.0, -fnum(close.get(n, 0))) for n in led.index if under(str(led.loc[n, "PARENT"]) if "PARENT" in led else "", "Bank Accounts"))
    S["borrowings"] = round(bor, 2); S["investments"] = round(inv_, 2); S["bank_balances"] = round(bank, 2)
    # entity type from names
    names = " | ".join(list(D["groups"]["NAME"].astype(str)) + list(led.index.astype(str))).lower()
    S["entity_scores"] = {k: sum(names.count(w) for w in ws) for k, ws in ENTITY_WORDS.items()}
    S["receipts_share"] = round(cnt("Receipt") / max(1, len(v)), 3); S["sales_share"] = round(cnt("Sales") / max(1, len(v)), 3)
    return S

def decide(cid, S):
    R = rules(cid); G = R["global"]; out = {}; prop = {"global": {}, "use_cases": {}, "applicability": {}}
    sc = S["entity_scores"]; ent = max(sc, key=sc.get) if any(sc.values()) else "unknown"
    # an association collects most of its money as receipts from members; its monthly bills may be a Sales-type voucher
    # ("Maintenance Bill"), so the sales share is not used once the names clearly say association
    assoc = ent == "association" and (S["receipts_share"] >= 0.5 and S["sales_share"] < 0.05 or S["receipts_share"] >= 0.3 and sc.get("association", 0) >= 10)
    if ent == "association" and not assoc: ent = sorted(sc, key=sc.get)[-2] if len(sc) > 1 else ent
    entity = {"type": "apartment_owners_association" if assoc else ent, "confidence": "high" if (assoc or sc.get(ent, 0) >= 10) else "medium" if sc.get(ent, 0) >= 3 else "low",
              "why": f"name signals {dict(sorted(sc.items(), key=lambda x: -x[1])[:3])}; receipts are {S['receipts_share']:.0%} of vouchers, sales invoices {S['sales_share']:.1%}"}
    def cur(path):
        d = R
        for k in path:
            if not isinstance(d, dict) or k not in d: return None
            d = d[k]
        return d
    def put(path, val, why, coverage=False):
        """coverage=True: the setting brings in balances the standard rules cannot see (it may add findings by design)"""
        if cur(path) == val: return {"key": ".".join(path), "value": val, "why": why, "already_set": True}
        d = prop
        for k in path[:-1]: d = d.setdefault(k, {})
        d[path[-1]] = val; return {"key": ".".join(path), "value": val, "was": cur(path), "why": why, "coverage": coverage}
    terms = 30 if (assoc and not S["debtor_terms_set"]) else None   # dues / maintenance / licence fees are billed monthly
    # ---- UC1
    t1 = []
    if S["receivables"] <= 0 and S["credit_sales"] <= 0:
        out["UC1"] = ("not_applicable", "no customer balances and no sales to customers in Tally", [])
    else:
        if S["pooled_candidates"]:
            t1.append(put(["use_cases", "UC1", "thresholds", "pooled_ledgers"], [p["ledger"] for p in S["pooled_candidates"]],
                          "large customer balances kept as one running ledger, not bill by bill: " + ", ".join(f"{p['ledger']} ₹{p['balance']:,.0f} ({p['receipts']} receipts)" for p in S["pooled_candidates"][:3]), coverage=True))
        # No default credit days are proposed (general data rule): missing terms are reported as Missing, the owner supplies them.
        bw = S["debtors_billwise"] / max(1, S["debtors"])
        if bw < 0.3 and not S["pooled_candidates"]:
            out["UC1"] = ("applicable_data_missing", f"only {bw:.0%} of customers are kept bill-wise in Tally, so ageing is incomplete - switch on bill-wise details for customers", t1)
        else:
            out["UC1"] = ("applicable_with_tuning" if t1 else "applicable", "customer balances ₹{:,.0f}; {} of {} customers bill-wise".format(S["receivables"], S["debtors_billwise"], S["debtors"]), t1)
    # ---- UC2
    ratio = S["credit_sales_to_collections"]
    if S["credit_sales"] <= 0 or assoc:
        out["UC2"] = ("not_applicable", ("the business does not sell on credit to customers" if S["credit_sales"] <= 0 else
                      "members are billed their dues (maintenance bills), not sold to on credit; no credit limits are used"), [])
        if out["UC2"][0] == "not_applicable": prop["applicability"]["UC2"] = out["UC2"][1]
    elif S["limits_set"] == 0:
        out["UC2"] = ("applicable_data_missing", f"customers buy on credit (₹{S['credit_sales']:,.0f} of sales to customers) but no credit limit is set in Tally for any of the {S['debtors']} customers: set limits for the largest balances; until then large balances without a limit are reported", [])
    else:
        out["UC2"] = ("applicable", f"{S['limits_set']} customers have a credit limit in Tally", [])
    # ---- UC3
    goods = S["sales_with_stock"] / max(1, S["sales_invoices"])
    if S["sales_invoices"] == 0 or (goods < 0.05 and S["delivery_notes"] == 0 and S["sales_orders"] == 0):
        why = "no goods are dispatched: " + (f"only {S['sales_with_stock']} of {S['sales_invoices']} sales invoices carry stock items and there are no delivery notes or sales orders" if S["sales_invoices"] else "there are no sales invoices")
        out["UC3"] = ("not_applicable", why, []); prop["applicability"]["UC3"] = why
    else:
        out["UC3"] = ("applicable", f"{S['sales_with_stock']} of {S['sales_invoices']} sales invoices carry goods" + (f"; {S['delivery_notes']} delivery notes" if S["delivery_notes"] else ""), [])
    # ---- UC4
    t4 = []
    if S["by_type"].get("Payment", {}).get("count", 0) == 0 and S["by_type"].get("Purchase", {}).get("count", 0) == 0:
        out["UC4"] = ("not_applicable", "no payments and no purchase bills in Tally", [])
    else:
        if S["recurring_payees"] >= 3:
            t4.append(put(["use_cases", "UC4", "thresholds", "payment_recurring_min_count"], 4, f"{S['recurring_payees']} payees are paid the same fixed amount 4+ times (e.g. {', '.join(S['recurring_payee_examples'][:3])}) - instalments, not duplicates"))
        if S["payment_reversals"] >= 1:
            t4.append(put(["use_cases", "UC4", "thresholds", "payment_reversal_clears"], True, f"{S['payment_reversals']} payment(s) were followed by a receipt of the same amount from the payee (bounced / cancelled cheques)"))
        # Same-bill and same-amount payment checks are visible rules on the rules sheet (no hidden company setting is proposed).
        if S["recurring_invoices"] >= 3:
            t4.append(put(["use_cases", "UC4", "thresholds", "invoice_distinct_narration_clears"], True, f"{S['recurring_invoices']} parties are billed the same amount repeatedly with different narrations (monthly fixed charges)"))
        out["UC4"] = ("applicable_with_tuning" if t4 else "applicable", f"{S['by_type'].get('Payment', {}).get('count', 0)} payments and {S['by_type'].get('Purchase', {}).get('count', 0)} purchase bills", t4)
    # ---- UC5
    t5 = []
    if S["payables"] <= 0 and S["payments_against_bills"] == 0:
        out["UC5"] = ("not_applicable", "no supplier balances and no payments against supplier bills", [])
    elif S["payments_against_bills"] == 0:
        out["UC5"] = ("applicable_data_missing", "suppliers are paid, but no payment is matched to a supplier bill in Tally (bill-wise details off), so payment timing cannot be measured", [])
    else:
        # No vendor credit-day proposal: suppliers without terms in Tally are reported as Missing (general data rule).
        if S["utility_payees"]:
            rx = "|".join(re.escape(x.upper()) for x in S["utility_payees"][:12])
            t5.append(put(["use_cases", "UC5", "thresholds", "early_exclude_parties_regex"], rx, "utilities and government bodies are paid when billed, not on credit terms: " + ", ".join(S["utility_payees"][:4])))
        # No cost-of-funds or MSME proposals: those checks are removed (early payment is a fact-only check; MSME is removed).
        out["UC5"] = ("applicable_with_tuning" if t5 else "applicable", f"{S['payments_against_bills']} supplier payments matched to bills", t5)
    # ---- housing society use cases: for an association they are proposed ON. Each reads Tally plus the society's own registers
    # (resident app, gateway, meters, contracts, minutes ...); a register not added yet is reported as Missing, never assumed.
    if assoc:
        for uc in SOCIETY_UCS:
            if not (R["use_cases"].get(uc) or {}).get("enabled"):
                prop["use_cases"].setdefault(uc, {})["enabled"] = True
            out[uc] = ("applicable", "housing society check: " + R["use_cases"][uc]["description"].rstrip("."), [])
        rx36 = "suspense|unidentified|to be identified"
        if ((R["use_cases"].get("UC36") or {}).get("thresholds") or {}).get("suspense_ledger_regex") != rx36:
            # the payment-gateway / collection clearing ledger settles in bulk; UC55 reconciles it transaction by transaction
            prop["use_cases"].setdefault("UC36", {}).setdefault("thresholds", {})["suspense_ledger_regex"] = rx36
    if assoc: prop["entity_type"] = "apartment_owners_association"
    for k in ("global", "use_cases", "applicability"):
        if not prop[k]: prop.pop(k)
    ucs = {}
    for k, (o, w, t) in out.items():
        new = [x for x in t if not x.get("already_set")]; kept = [x for x in t if x.get("already_set")]
        if o == "applicable_with_tuning" and not new: o = "applicable"
        ucs[k] = {"outcome": o, "why": w, "tuning": new, "already_set": kept}
    return {"company": cid, "profiled_at": now(), "entity": entity, "use_cases": ucs, "proposal": prop, "signals": S}

def _strip(prop, key):
    """remove one dotted key from the proposal (and empty parents)"""
    path = key.split("."); stack = [prop]; d = prop
    for k in path[:-1]:
        d = d.get(k) if isinstance(d, dict) else None
        if d is None: return
        stack.append(d)
    d.pop(path[-1], None)
    for i in range(len(path) - 2, -1, -1):
        if not stack[i + 1]: stack[i].pop(path[i], None)

def _findings(cid, R, D):
    import run_usecases as ru
    F = ru.Findings(cid, R); res = {}
    for uc in ("UC1", "UC2", "UC3", "UC4", "UC5"):
        if (R.get("applicability") or {}).get(uc) or not R["use_cases"][uc].get("enabled", True): res[uc] = None; continue
        b = len(F.rows)
        try: getattr(ru, uc.lower())(D, F)
        except Exception as e: res[uc] = {"error": str(e)}; continue
        rows = F.rows[b:]; res[uc] = {"n": len(rows), "amount": round(sum(r["amount_at_stake"] for r in rows), 2), "refs": sorted(r["finding_id"] for r in rows),
                                      "rows": {r["finding_id"]: (r["title"], r["amount_at_stake"]) for r in rows}}
    return res

def preview(cid, P):
    """What the proposal would change, measured by running UC1-UC5 on this company's data with today's rules and with the
    proposal. A tuning that changes nothing on the current data is dropped from the proposal (it stays listed as 'no effect')."""
    import copy, run_usecases as ru
    from common import deep_merge
    D = ru.load(cid); R0 = rules(cid); base = _findings(cid, R0, D)
    P["optional"] = {}; P["review"] = {}
    for uc, x in P["use_cases"].items():
        for t in x["tuning"]:                                   # each setting is tried on its own against today's rules
            one = {}; d = one; ks = t["key"].split(".")
            for k in ks[:-1]: d = d.setdefault(k, {})
            d[ks[-1]] = t["value"]
            r1 = _findings(cid, deep_merge(copy.deepcopy(R0), one), D)
            eff = {}
            for u in r1:
                b0, b1 = set((base[u] or {}).get("refs", [])), set((r1[u] or {}).get("refs", []))
                if b0 != b1: eff[u] = {"today": len(b0), "after": len(b1), "cleared": len(b0 - b1), "added": len(b1 - b0)}
            t["effect"] = eff
            gone = [base[u]["rows"][f] for u in eff for f in set(base[u]["refs"]) - set((r1[u] or {}).get("refs", []))]
            new_ = [r1[u]["rows"][f] for u in eff if r1[u] for f in set(r1[u]["refs"]) - set((base[u] or {}).get("refs", []))]
            t["cleared_items"] = [f"{a} (₹{b:,.0f})" for a, b in sorted(gone, key=lambda x: -x[1])][:10]
            t["new_items"] = [f"{a} (₹{b:,.0f})" for a, b in sorted(new_, key=lambda x: -x[1])][:10]
            big = R0["severity_model"]["bands"]["high"]
            if not eff: t["class"] = "no_effect"
            elif t.get("coverage"): t["class"] = "clears"                       # adds the hidden balances on purpose
            elif any(e["added"] for e in eff.values()): t["class"] = "stricter"     # would raise new flags: offered, never proposed by default
            elif any(b >= big for _, b in gone): t["class"] = "review"          # would clear a large flag: the owner looks at it first
            else: t["class"] = "clears"
            if t["class"] != "clears":
                _strip(P["proposal"], t["key"])
                if t["class"] == "stricter": P["optional"][t["key"]] = t["value"]
                if t["class"] == "review": P["review"][t["key"]] = t["value"]
        x["no_effect"] = [t for t in x["tuning"] if t["class"] == "no_effect"]
        x["optional"] = [t for t in x["tuning"] if t["class"] == "stricter"]
        x["review"] = [t for t in x["tuning"] if t["class"] == "review"]
        x["tuning"] = [t for t in x["tuning"] if t["class"] == "clears"]
        if x["outcome"] == "applicable_with_tuning" and not (x["tuning"] or x["review"]): x["outcome"] = "applicable"
    for k in ("global", "use_cases"):
        if k in P["proposal"] and not P["proposal"][k]: P["proposal"].pop(k)
    R1 = deep_merge(copy.deepcopy(R0), {k: v for k, v in P["proposal"].items() if k != "entity_type"})
    after = _findings(cid, R1, D)
    P["impact"] = {u: {"today": base[u] and {"n": base[u].get("n"), "amount": base[u].get("amount")},
                       "with_proposal": after[u] and {"n": after[u].get("n"), "amount": after[u].get("amount")},
                       "kept": len(set((base[u] or {}).get("refs", [])) & set((after[u] or {}).get("refs", []))),
                       "removed": len(set((base[u] or {}).get("refs", [])) - set((after[u] or {}).get("refs", []))),
                       "added": len(set((after[u] or {}).get("refs", [])) - set((base[u] or {}).get("refs", [])))} for u in base}
    return P

def run(cid):
    S = measure(cid); P = preview(cid, decide(cid, S))
    d = cdir(cid, "profile"); os.makedirs(d, exist_ok=True)
    old = read_json(os.path.join(d, "profile.json"), {})
    if old and old.get("use_cases"):
        P["changed_since_last"] = {k: f"{old['use_cases'].get(k, {}).get('outcome')} -> {v['outcome']}" for k, v in P["use_cases"].items()
                                   if old["use_cases"].get(k, {}).get("outcome") != v["outcome"]}
    write_json(os.path.join(d, "profile.json"), P)
    open(os.path.join(d, "profile.md"), "w", encoding="utf-8").write(summary(P))
    return P

LABEL = {"applicable": "Applicable", "applicable_with_tuning": "Applicable, with company settings", "applicable_data_missing": "Applicable, but Tally lacks data",
         "not_applicable": "Not applicable"}

def summary(P):
    S = P["signals"]; e = P["entity"]
    lines = [f"Company profile: {P['company']}  ({S['from']} to {S['to']}, {S['vouchers']:,} vouchers)",
             f"Business looks like: {e['type'].replace('_', ' ')} ({e['confidence']} confidence) - {e['why']}", ""]
    for uc, x in P["use_cases"].items():
        lines.append(f"{uc}: {LABEL[x['outcome']]} - {x['why']}")
        fx = lambda t: "; ".join((f"{u}: {e['added']} new" if t.get("coverage") else f"{u}: {e['cleared']} cleared" + (f", {e['added']} new" if e["added"] else "")) for u, e in t["effect"].items())
        def items(t):
            for k_, lab in (("cleared_items", "would clear"), ("new_items", "would add")):
                if t.get(k_): lines.append(f"         {lab}: " + "; ".join(t[k_][:5]))
        for t in x["tuning"]:
            lines.append(f"     proposed: {t['key']} = {t['value']}" + (f" (now {t['was']})" if t.get("was") is not None else "") + f" - {t['why']}  [{fx(t)}]"); items(t)
        for t in x.get("review", []):
            lines.append(f"     recommended, owner looks first (clears a large flag): {t['key']} = {t['value']} - {t['why']}  [{fx(t)}]"); items(t)
        for t in x.get("optional", []):
            lines.append(f"     optional, not recommended by default (stricter check, adds flags): {t['key']} = {t['value']} - {t['why']}  [{fx(t)}]"); items(t)
        for t in x.get("no_effect", []): lines.append(f"     considered, not proposed (changes nothing today): {t['key']} = {t['value']}")
        for t in x.get("already_set", []): lines.append(f"     already set: {t['key']} = {t['value']}")
        im = P.get("impact", {}).get(uc)
        if im and im["today"] is not None and im["today"].get("amount") is not None:   # a use case that errored is reported elsewhere, not formatted here
            w = im["with_proposal"]
            lines.append(f"     findings today {im['today']['n']} (₹{im['today']['amount']:,.0f})" + (f" -> with the proposal {w['n']} (₹{w['amount']:,.0f}): {im['kept']} kept, {im['removed']} cleared, {im['added']} new" if w else " -> with the proposal: switched off"))
    if P.get("changed_since_last"): lines += ["", "Changed since the last profile: " + "; ".join(f"{k} {v}" for k, v in P["changed_since_last"].items())]
    lines += ["", "Nothing is applied until the owner confirms (python scripts/company_profile.py apply <company_id>)."]
    return "\n".join(lines) + "\n"

def apply(cid, skip=(), add=(), accept_review=False):
    """skip: dotted keys (e.g. use_cases.UC5.thresholds.cost_of_funds_pct) or use-case ids (UC2 = keep it applicable) the owner declined"""
    import copy
    P = read_json(cdir(cid, "profile", "profile.json"), {})
    if not P: raise SystemExit("run the profile first")
    prop = copy.deepcopy(P.get("proposal") or {})
    for k in skip:
        if re.fullmatch(r"UC\d+", k):
            (prop.get("applicability") or {}).pop(k, None); (prop.get("use_cases") or {}).pop(k, None)
        else: _strip(prop, k)
    extra = dict(P.get("review") or {}) if accept_review else {}
    pool = {**(P.get("review") or {}), **(P.get("optional") or {})}
    for k in add:                                               # settings the owner chose to switch on after looking at them
        if k not in pool: raise SystemExit(f"{k} is not one of the recommended / optional settings in the profile")
        extra[k] = pool[k]
    for k, val in extra.items():
        if k in skip: continue
        d = prop; ks = k.split(".")
        for x in ks[:-1]: d = d.setdefault(x, {})
        d[ks[-1]] = val
    for k in ("applicability", "use_cases", "global"):
        if k in prop and not prop[k]: prop.pop(k)
    p = company_cfg_path(cid, "rules.yaml"); os.makedirs(os.path.dirname(p), exist_ok=True)
    import yaml
    cur = {}
    if os.path.exists(p):
        shutil.copy2(p, p + ".bak_" + dt.datetime.now().strftime("%Y%m%d%H%M%S")); cur = yaml.safe_load(open(p, encoding="utf-8")) or {}
    from common import deep_merge
    newr = deep_merge(cur, {k: v for k, v in prop.items() if k != "entity_type"})
    with open(p, "w", encoding="utf-8") as f:
        f.write(f"# {cid} - company rules (merged over config/rules.yaml). From the company profile of {P['profiled_at'][:10]}, confirmed by the owner {dt.date.today()}.\n")
        yaml.safe_dump(newr, f, sort_keys=False, allow_unicode=True)
    if prop.get("entity_type"):
        cy = os.path.join(ROOT, "config", "companies.yaml"); txt = open(cy, encoding="utf-8").read()
        from common import company_cfg
        tn = company_cfg(cid).get("tally_name", "")
        if tn and re.search(r'tally_name:\s*"?' + re.escape(tn) + r'"?\s*\n((?:\s{4,}.*\n)*?)\s{4,}entity_type:\s*\S+', txt):
            txt = re.sub(r'(tally_name:\s*"?' + re.escape(tn) + r'"?\s*\n(?:\s{4,}.*\n)*?\s{4,}entity_type:\s*)\S+', r"\g<1>" + prop["entity_type"], txt, count=1)
            open(cy, "w", encoding="utf-8").write(txt)
    import common; common._RULES.clear()
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    with open(os.path.join(ROOT, "logs", "rules_changes.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": now(), "company": cid, "source": "company profile (owner confirmed)", "skipped": list(skip), "added": list(extra), "applied": prop}, ensure_ascii=False, default=str) + "\n")
    return p

if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2: print(__doc__); sys.exit(2)
    if a[0] == "run": print(summary(run(a[1])))
    elif a[0] == "show": print(open(cdir(a[1], "profile", "profile.md"), encoding="utf-8").read())
    elif a[0] == "apply":
        sk = a[a.index("--skip") + 1].split(",") if "--skip" in a else []
        ad = a[a.index("--add") + 1].split(",") if "--add" in a else []
        print("saved", apply(a[1], sk, ad, "--accept-review" in a))
    else: print(__doc__); sys.exit(2)
