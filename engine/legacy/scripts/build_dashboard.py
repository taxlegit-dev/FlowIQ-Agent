"""build_dashboard.py - builds dashboard/data.json, the single data bundle the dashboard artifact renders.
Every number on the dashboard comes from this file (nothing hard-coded in the page).
Usage: python scripts/build_dashboard.py
"""
import glob, json, os, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import ROOT, cdir, read_csv, read_json, write_json, fnum, now, company_ids, company_alias, rules, TODAY, fy_of, load_yaml, company_cfg, evidence_cfg, playbooks

_BILL_CACHE = {}
def billing(cid, asof):
    """(annual billing to customers, annual billing by suppliers) up to `asof`: debits to customers excluding receipts / credits to
    suppliers excluding payments, last 12 months, annualised from the days of books held (min 90) - the CFO MIS basis."""
    try:
        key = (cid, str(asof))
        if key in _BILL_CACHE: return _BILL_CACHE[key]
        from run_usecases import load
        from cfo_mis import _annual, _lp_sets
        D = load(cid); L = D["L_live"]; deb, cred = _lp_sets(D); a = pd.Timestamp(asof)
        b, _ = _annual(L, L["ledger"].isin(deb) & (L["a"] < 0) & ~L["BASETYPE"].isin(["Receipt", "Contra"]), a, -1)
        p, _ = _annual(L, L["ledger"].isin(cred) & (L["a"] > 0) & ~L["BASETYPE"].isin(["Payment", "Contra"]), a, 1)
        _BILL_CACHE[key] = (b, p); return b, p
    except Exception:
        return 0.0, 0.0

def fin_position(cid):
    snaps = sorted(glob.glob(os.path.join(cdir(cid, "data", "balances"), "*")))
    if not snaps: return {}
    from detect_changes import remap_trial_balance
    tb = remap_trial_balance(read_csv(os.path.join(snaps[-1], "trial_balance.csv")), cid)   # company group_mapping
    if tb.empty: return {}
    tb["c"] = tb["closing"].map(fnum); tb["dr"] = tb["dr"].map(fnum); tb["cr"] = tb["cr"].map(fnum)
    g = lambda pg: tb[tb["primary_group"] == pg]["c"].sum()
    asof = tb["as_on"].iloc[0]; pfrom = tb["period_from"].iloc[0]
    days = max(1, (pd.Timestamp(asof) - pd.Timestamp(pfrom)).days + 1)
    # Income and expense ledgers: the movement in the period (closing less opening). The rebuilt trial balance carries earlier
    # years in a P&L ledger's opening, where Tally starts each financial year at nil, so the closing alone overstates the period.
    tb["o"] = tb["opening"].map(fnum) if "opening" in tb else 0.0
    mv = lambda pg: (tb[tb["primary_group"] == pg]["c"] - tb[tb["primary_group"] == pg]["o"]).sum()
    revenue = mv("Sales Accounts"); purchases = -mv("Purchase Accounts") - mv("Direct Expenses")
    deb = tb[tb["primary_group"] == "Sundry Debtors"]["c"]; cre = tb[tb["primary_group"] == "Sundry Creditors"]["c"]
    ar = -deb[deb < 0].sum(); ap = cre[cre > 0].sum()          # gross: debit-balance debtors / credit-balance creditors
    adv_to_vendors = -cre[cre < 0].sum(); adv_from_customers = deb[deb > 0].sum()
    inv = -g("Stock-in-Hand")
    cash = -g("Cash-in-Hand") - g("Bank Accounts")
    dt_ = g("Duties & Taxes")
    gst = tb[tb["primary_group"] == "Duties & Taxes"]
    itc = -gst[gst["ledger"].str.upper().str.contains("CGST|SGST|IGST") & (gst["c"] < 0)]["c"].sum()
    billed, purch = billing(cid, asof)
    # DSO / DPO: the same basis as the CFO MIS - receivables / payables against what customers / suppliers were billed (incl.
    # GST, as the balances are) over the last 12 months, annualised when the books hold less than a year
    dso = ar / billed * 365 if billed > 0 else (ar / revenue * days if revenue > 0 else None)
    dpo = ap / purch * 365 if purch > 0 else (ap / purchases * days if purchases > 0 else None)
    dio = inv / purchases * days if purchases > 0 else None
    # monthly trend from vouchers (revenue / purchases per month)
    return {"as_on": asof, "period_from": pfrom, "days": days, "revenue": round(revenue, 2), "purchases_and_direct": round(purchases, 2),
            "receivables": round(ar, 2), "payables": round(ap, 2), "advances_to_vendors": round(adv_to_vendors, 2),
            "advances_from_customers": round(adv_from_customers, 2), "cash_bank": round(cash, 2), "inventory": round(inv, 2),
            "duties_taxes_net": round(dt_, 2), "gst_input_balance": round(itc, 2),
            "dso": round(dso, 1) if dso is not None else None, "dpo": round(dpo, 1) if dpo is not None else None,
            "dio": round(dio, 1) if dio is not None else None,
            "ccc": round((dso or 0) + (dio or 0) - (dpo or 0), 1) if dso is not None else None,
            "working_capital": round(ar + inv + max(cash, 0) - ap, 2),
            "basis": "Trial balance rebuilt from Tally: ledger opening (current period) + vouchers; DSO = receivables / annual billing to customers x 365, DPO = payables / annual billing by suppliers x 365 (as in the CFO MIS); DIO on period-to-date"}

def monthly(cid):
    ps = glob.glob(os.path.join(cdir(cid, "data", "transactions"), "*", "*", "vouchers.csv"))
    if not ps: return []
    v = pd.concat([read_csv(p) for p in ps]); v = v[(v["is_active"] != "False") & (v["ISCANCELLED"] != "Yes") & (v["ISOPTIONAL"] != "Yes")]
    v["a"] = v["total_debit"].map(fnum)
    m = v.pivot_table(index="period", columns="BASETYPE", values="a", aggfunc="sum").fillna(0)
    out = []
    for p, r in m.iterrows():
        out.append({"period": p, "sales": round(r.get("Sales", 0), 2), "purchase": round(r.get("Purchase", 0), 2),
                    "receipts": round(r.get("Receipt", 0), 2), "payments": round(r.get("Payment", 0), 2),
                    "credit_notes": round(r.get("Credit Note", 0), 2)})
    return out

def ageing(cid):
    snaps = sorted(glob.glob(os.path.join(cdir(cid, "data", "balances"), "*")))
    if not snaps: return {}
    r = read_csv(os.path.join(snaps[-1], "bills_receivable.csv"))
    from common import overdue_as_of; r = overdue_as_of(r, cid)
    if r.empty: return {}
    edges = rules(cid)["use_cases"]["UC1"]["thresholds"]["ageing_buckets"]
    labels = ["Not due"] + [f"{a+1}-{b}" for a, b in zip([0] + edges[:-1], edges)] + [f"{edges[-1]}+"]
    labels[1] = f"1-{edges[0]}"
    r["o"] = r["outstanding"].map(fnum); r["d"] = r["overdue_days"].map(fnum)
    def b(d):
        if d <= 0: return labels[0]
        for i, e in enumerate(edges):
            if d <= e: return labels[i + 1]
        return labels[-1]
    r["bucket"] = r["d"].map(b)
    buckets = [{"bucket": l, "amount": round(r[(r["bucket"] == l) & (r["o"] > 0)]["o"].sum(), 2)} for l in labels]
    top = r[r["d"] > 0].groupby("party")["o"].sum().sort_values(ascending=False).head(10)
    tb = read_csv(os.path.join(snaps[-1], "trial_balance.csv")); led = (-tb.set_index("ledger")["closing"].map(fnum))
    return {"buckets": buckets, "top_overdue": [{"party": p, "billwise_overdue": round(a, 2), "ledger_balance": round(float(led.get(p, 0)), 2)} for p, a in top.items()],
            "note": "Bill-wise from Tally. Where bill-wise exceeds the ledger balance, receipts are On Account / unallocated - findings cap at the ledger balance."}

def contacts_table(cid):
    """Settings > B. Contacts: ONLY customers (Sundry Debtors) for whom no real contact was found in any configured contact
    source - contacts saved in Settings, the contact sheet, Tally ledger email/mobile, contact lists in the data sources
    (Settings > C) and Gmail history (a Gmail address is only a suggestion until confirmed)."""
    try:
        import copy
        from action_engine import contacts, user_settings
        from run_usecases import load
        D = load(cid); S = copy.deepcopy(user_settings(cid))
        C = contacts(cid, D, S)
        lp = D["lp"]; br = D["bills_receivable"].copy(); tb = D["trial_balance"]
        out_bal, od_bal = {}, {}
        if not br.empty:
            br["o"] = br["outstanding"].map(fnum); br["d"] = br["overdue_days"].map(fnum)
            out_bal = br.groupby("party")["o"].sum().to_dict(); od_bal = br[br["d"] > 0].groupby("party")["o"].sum().to_dict()
        led = (-tb.set_index("ledger")["closing"].map(fnum)).to_dict() if not tb.empty and "ledger" in tb else {}
        f = read_csv(cdir(cid, "findings", "findings_latest.csv")); infind = {}
        if not f.empty and "party" in f:
            for pty in f["party"].astype(str): infind[pty] = infind.get(pty, 0) + 1
        pooled = set((((rules(cid).get("use_cases") or {}).get("UC1") or {}).get("thresholds") or {}).get("pooled_ledgers") or [])   # member-dues pools are not contactable parties
        cust = [n for n in D["ledgers"]["NAME"] if lp.get(n) == "Sundry Debtors" and n not in pooled]
        missing, found = [], {}
        for n in cust:
            c = C.get(n)
            if c and c.get("status") == "Confirmed":
                k = c.get("source", "")
                k = "Data source" if k.startswith("Data source") else k
                found[k] = found.get(k, 0) + 1; continue
            missing.append({"party": n, "ledger_balance": round(float(led.get(n, 0) or 0), 2), "outstanding": round(float(out_bal.get(n, 0) or 0), 2),
                            "overdue": round(float(od_bal.get(n, 0) or 0), 2), "findings": infind.get(n, 0),
                            "suggested_email": (c or {}).get("email", "") if c else "", "suggested_person": (c or {}).get("person", "") if c else "",
                            "suggested_from": (c or {}).get("source", "") if c else ""})
        missing.sort(key=lambda x: (-x["findings"], -abs(x["ledger_balance"]), -x["outstanding"], x["party"].lower()))
        reg = read_csv(cdir(cid, "evidence", "contact_registers.csv")); sug = read_csv(cdir(cid, "evidence", "gmail_contact_suggestions.csv"))
        sp = S["contacts"].get("sheet_path") or ""
        checked = [{"source": "Contacts saved in Settings", "on": True, "found": found.get("Settings", 0)},
                   {"source": "Contact sheet " + (sp if not sp.lower().startswith("http") else "(Google Sheet - read as a data source)"), "on": bool(sp),
                    "found": found.get("Contact sheet", 0), "note": "" if sp.lower().startswith("http") or os.path.exists(sp if os.path.isabs(sp) else os.path.join(ROOT, sp.replace("<company>", cid))) else "file not found"},
                   {"source": "Tally ledger email / mobile", "on": bool(S["contacts"].get("use_tally", True)), "found": found.get("Tally", 0)},
                   {"source": "Contact lists in data sources (Settings C)", "on": True, "found": found.get("Data source", 0), "note": f"{len(reg)} contact rows read"},
                   {"source": "Gmail history (suggestions)", "on": bool(S["contacts"].get("use_gmail_suggestions", True)), "found": 0,
                    "note": (f"{len(sug)} suggestion(s) from saved emails" if len(sug) else ("no customer addresses in the saved emails yet" if any(x["kind"] == "gmail" for x in __import__("sources").company_sources(cid)) else "needs a Gmail data source in Settings C"))}]
        return {"customers": len(cust), "with_contact": len(cust) - len(missing), "missing": missing, "checked": checked}
    except Exception as e:
        return {"customers": 0, "with_contact": 0, "missing": [], "checked": [], "error": str(e)[:300]}

def _tally_write(cid):
    c = read_json(os.path.join(ROOT, "config", "tally_write.json"), {}) or {}
    on = (cid in (c.get("enabled_companies") or [])) and not cid.startswith("_")
    return {"enabled": on, "ops": c.get("allowed_ops", []) if on else [], "max_amount": c.get("max_amount", 0)}

def sources_status(cid):
    try:
        import sources as SRC; return SRC.status(cid)
    except Exception as e:
        return [{"name": "error", "state": "error", "detail": str(e)[:300]}]

def _whatsapp(cid):
    try: return __import__("whatsapp_send").dashboard_info(cid)
    except Exception as e: return {"configured": False, "error": str(e)[:200]}

def _type_labels(cos):
    """Plain-English name of every action type (engine list + the labels prepared for each company)."""
    try:
        from action_engine import TYPE_LABEL
        out = dict(TYPE_LABEL)
    except Exception:
        out = {}
    for c in cos:
        for p in (c.get("prepared") or {}).values():
            a = (p or {}).get("action") or {}
            if a.get("type") and a.get("type_label"): out.setdefault(a["type"], a["type_label"])
    return out


def company_bundle(cid):
    R = rules(cid)
    import finding_review
    fall = read_csv(cdir(cid, "findings", "findings_latest.csv"))
    prepared = read_json(cdir(cid, "actions", "prepared_actions.json"), {}).get("prepared", {})
    # only findings Claude has reviewed and kept, and that have a prepared action, are shown (a UC2 alert folded into a UC3 hold is shown there)
    f = finding_review.kept(cid, fall); f = f[f["finding_id"].isin(set(prepared))] if not f.empty else f
    review = finding_review.summary(cid, fall)
    ucs = read_json(cdir(cid, "findings", "uc_status.json"))
    health = read_json(cdir(cid, "state", "data_health.json")); state = read_json(cdir(cid, "state", "sync_state.json"))
    sl = read_csv(cdir(cid, "sync", "sync_log.csv")); ch = read_csv(cdir(cid, "sync", "changes_log.csv"))
    fails = read_csv(cdir(cid, "sync", "failures.csv"))
    recon = sorted(glob.glob(os.path.join(cdir(cid, "sync", "reconciliation"), "*", "recon_summary.json")))
    ol = read_csv(cdir(cid, "outcomes", "outcome_ledger.csv"))
    actions = read_json(cdir(cid, "actions", "actions.json"), {"actions": []})
    reps = sorted(p for p in glob.glob(os.path.join(cdir(cid, "reports"), "*", "*")) if os.path.basename(os.path.dirname(p)) != "download")
    def recs(df, cols=None, n=None):
        if df.empty: return []
        d = df if cols is None else df[[c for c in cols if c in df.columns]]
        d = d.head(n) if n else d
        return json.loads(d.to_json(orient="records"))
    last = recs(sl.tail(30))
    last_ok = next((r for r in reversed(last) if r.get("status") in ("SUCCESS", "PARTIAL")), None)
    age_h = None
    if last_ok:
        age_h = round((pd.Timestamp.now() - pd.Timestamp(last_ok["finished_at"])).total_seconds() / 3600, 1)
    latest_run = last[-1]["run_id"] if last else ""
    chg = ch[ch["sync_run_id"] == latest_run] if not ch.empty else ch
    fcols = ["finding_id", "use_case", "use_case_name", "severity", "title", "party", "item", "voucher_refs", "amount_at_stake",
             "expected_impact", "outcome_metric", "root_cause_hypothesis", "evidence_summary", "evidence_status", "recommended_action",
             "owner_role", "sla_days", "detected_on", "first_seen", "status", "rule_id_triggered", "is_demo", "counted_in_outcomes",
             "priority_score", "extra"]
    return {
        "company_id": cid, "name": company_alias(cid), "books_as_of": state.get("books_as_of", ""),
        "provenance": "LIVE TALLY" if any(r.get("status") != "FAILED" for r in last) else "SYNC FAILED",
        "source_note": "TallyPrime (read-only)",
        "position": fin_position(cid), "monthly": monthly(cid), "ageing": ageing(cid),
        "findings": recs(f, fcols),
        "use_cases": ucs.get("use_cases", {}),
        "health": health, "data_inventory": read_json(cdir(cid, "state", "data_inventory.json")), "sync": {"last_success": last_ok, "age_hours": age_h, "alert": (age_h is None or age_h > 36),
                                   "history": last, "changes_latest": recs(chg, None, 300),
                                   "changes_summary": chg["change"].value_counts().to_dict() if not chg.empty else {},
                                   "failures_7d": recs(fails.tail(20)), "state": state,
                                   "reconciliation": read_json(recon[-1]) if recon else None},
        "outcomes": recs(ol), "actions": actions.get("actions", []),
        "prepared": prepared,
        "review": {"kept": review.get("kept", 0), "pending": review.get("pending", []), "dropped": review.get("dropped", [])},
        "outcomes_summary": read_json(cdir(cid, "outcomes", "outcomes.json"), {}),
        "snapshots": [read_json(x) for x in sorted(glob.glob(os.path.join(cdir(cid, "state", "snapshots"), "*.json")))[-90:]],
        "changes": recs(ch[ch["table"].isin(["vouchers", "ledgers"]) & (ch["sync_run_id"] != (sl.iloc[0]["run_id"] if not sl.empty else ""))].tail(3000)) if not ch.empty else [],
        "revisions": recs(read_csv(cdir(cid, "history", "voucher_revisions.csv")), ["voucher_key", "superseded_in_sync", "superseded_at", "DATE",
                          "VOUCHERTYPENAME", "VOUCHERNUMBER", "PARTYLEDGERNAME", "total_debit", "NARRATION", "ISCANCELLED"]),
        "contacts": contacts_table(cid), "sources_status": sources_status(cid), "tally_write": _tally_write(cid), "whatsapp": _whatsapp(cid), "evidence_coverage": __import__("evidence_index").coverage(cid), "evidence_files": __import__("common").read_csv(cdir(cid, "evidence", "evidence_index.csv")).head(300).to_dict("records"),
        "agent": read_json(os.path.join(ROOT, "logs", "agent_state.json"), {}),
        "enabled_use_cases": [k for k, v in R["use_cases"].items() if v.get("enabled", True)],
        "reports": [os.path.relpath(p, ROOT).replace("\\", "/") for p in reps][-40:],
        "downloads": _downloads(cid),
        # ---- multi-company scoping: everything the page needs for THIS company only
        "settings": _company_settings(cid), "evidence_catalog": evidence_cfg(cid),
        "entity_type": company_cfg(cid).get("entity_type", ""), "preview_only": bool(company_cfg(cid).get("preview_only")) and not cid.startswith("_"),
        "as_of_rule": company_cfg(cid).get("as_of", "latest_voucher"), "applicability": R.get("applicability") or {},
        "rules_use_cases": {k: {kk: v.get(kk) for kk in ("name", "enabled", "description", "rationale", "thresholds", "owner_role", "sla_days", "recommended_actions", "evidence_required")} for k, v in R["use_cases"].items()},
        "source_company": company_cfg(cid).get("source_company", cid), "playbooks": playbooks(cid),
        "uc_names": __import__("generate_mis").uc_names(cid)[0],
        # follow-ups: the communication history of every action, the current step and draft (followup_engine.py)
        "comms": read_json(cdir(cid, "comms", "comm_log.json"), {"actions": {}}),
        # day-by-day figures for the Before / After view (history/daily/<date>.json, written at the end of each day)
        "daily": [read_json(x) for x in sorted(glob.glob(os.path.join(cdir(cid, "history", "daily"), "*.json")))[-120:]],
        "followup_rules": R.get("followup") or {},
        # why each sent or closed action was created, for actions whose finding is no longer current (Closed tab)
        "why_archive": _why_archive(cid, set(f["finding_id"]) if not f.empty else set(), fall, prepared, actions.get("actions", [])),
    }

def _why_archive(cid, current, fall, prepared, actions):
    """For every action whose finding is no longer in today's list: the finding as it was when FlowIQ raised it
    (latest findings file that has it), the reason and checks from the prepared action, and the review decision."""
    want = {a["finding_id"] for a in actions if a.get("finding_id") not in current}
    if not want: return {}
    keep = ["finding_id", "use_case", "title", "party", "amount_at_stake", "expected_impact", "root_cause_hypothesis",
            "evidence_summary", "recommended_action", "voucher_refs", "first_seen", "detected_on", "severity"]
    found = {}
    files = [cdir(cid, "findings", "findings_latest.csv")] + sorted(glob.glob(os.path.join(cdir(cid, "findings", "history"), "findings_*.csv")), reverse=True)
    for p in files:
        d = fall if p.endswith("findings_latest.csv") else read_csv(p)
        if d is None or d.empty or "finding_id" not in d.columns: continue
        for r in json.loads(d[d["finding_id"].isin(want - set(found))][[c for c in keep if c in d.columns]].to_json(orient="records")):
            found[r["finding_id"]] = r
        if len(found) == len(want): break
    rl = read_csv(cdir(cid, "review", "review_log.csv")); rev = {}
    if not rl.empty:
        for r in rl[rl["finding_id"].isin(want) & (rl["decision"] == "keep")].to_dict("records"): rev[r["finding_id"]] = r
    out = {}
    for fid in want:
        P = prepared.get(fid) or {}; A = P.get("action") or {}
        rv = P.get("review") or ({"reason": rev[fid].get("reason", ""), "at": rev[fid].get("at", "")} if fid in rev else None)
        out[fid] = {"f": found.get(fid), "reason": P.get("reason", ""), "why_short": P.get("why_short", ""),
                    "review": {"reason": rv.get("reason", ""), "at": rv.get("at", "")} if rv else None,
                    "investigation": [{"check": x.get("check", ""), "result": x.get("result", ""), "source": x.get("source", "")} for x in (P.get("investigation") or [])][:12],
                    "type_label": A.get("type_label", ""), "closure": A.get("closure", "")}
    return out

def _downloads(cid):
    """The Download reports menu: copies each built report (report_center manifest) next to the dashboard page, which publishes
    them with it as reports/<company>/<file>. Generic: whatever the manifest lists is offered."""
    from common import safe_name
    man = read_json(cdir(cid, "reports", "download", "manifest.json"), {"reports": []})
    dest = os.path.join(ROOT, "dashboard", "reports", safe_name(cid)); out = []
    for old_ in glob.glob(os.path.join(dest, "*")):   # only the current files are published
        if os.path.isfile(old_): os.remove(old_)
    for r in man.get("reports", []):
        src = cdir(cid, "reports", "download", r.get("file", ""))
        row = {k: r.get(k) for k in ("id", "title", "group", "period", "format", "filename", "built_at", "covers", "ok", "error")}
        if r.get("ok") and os.path.isfile(src):          # published as base64 text: the artifact host serves text, not .xlsx; the page decodes it
            import base64
            os.makedirs(dest, exist_ok=True)
            with open(src, "rb") as f_in, open(os.path.join(dest, r["file"] + ".txt"), "w", encoding="ascii") as f_out: f_out.write(base64.b64encode(f_in.read()).decode("ascii"))
            row["path"] = f"reports/{safe_name(cid)}/{r['file']}.txt"; row["encoding"] = "base64"; row["bytes"] = os.path.getsize(src)
        else:
            row["ok"] = False
        out.append(row)
    return out

def _company_settings(cid):
    from action_engine import user_settings
    return user_settings(cid)

def build():
    R = rules()
    from action_engine import user_settings
    cos = [company_bundle(c) for c in company_ids()]
    for sbd in sorted(glob.glob(os.path.join(ROOT, "companies", "_SANDBOX_*"))):   # any company's sandbox with a completed test run
        sbid = os.path.basename(sbd)
        if not os.path.exists(os.path.join(sbd, "test_state.json")): continue
        src = company_cfg(sbid).get("source_company", sbid)
        if src not in company_ids(): continue
        sb = company_bundle(sbid); sb["name"] = f"Sandbox - {company_alias(src)} copy with practice entries"; sb["provenance"] = "SANDBOX"
        sb["source_note"] = "copy of the real fetch + practice entries; never Tally"; cos.append(sb)
    bundle = {"generated_at": now(), "currency": "INR", "companies": cos,
              "settings": {"email": user_settings()["email"]}, "evidence_catalog": load_yaml("evidence_types.yaml"), "triggers": read_json(os.path.join(ROOT, "config", "triggers.json"), {}),
              "rules": {"global": R["global"], "severity_model": R["severity_model"], "escalation_ladder": R["escalation_ladder"],
                        "outcome_mapping": R["outcome_mapping"],
                        "use_cases": {k: {kk: v.get(kk) for kk in ("name", "enabled", "description", "rationale", "thresholds", "owner_role", "sla_days", "recommended_actions", "evidence_required")} for k, v in R["use_cases"].items()}},
              "lineage": "Tally (XML over HTTP, read-only) -> raw/ (untouched XML + manifest) -> data/ (keyed, partitioned CSV) -> findings/ (rules.yaml) -> actions/ + outcomes/ -> this bundle",
              "playbooks": load_yaml("playbooks.yaml") if os.path.exists(os.path.join(ROOT, "config", "playbooks.yaml")) else {},
              "message_templates": load_yaml("message_templates.yaml") if os.path.exists(os.path.join(ROOT, "config", "message_templates.yaml")) else {},
              "type_labels": _type_labels(cos)}
    write_json(os.path.join(ROOT, "dashboard", "data.json"), bundle)
    return bundle

if __name__ == "__main__":
    b = build(); print("bundle:", sum(len(c["findings"]) for c in b["companies"]), "findings;", os.path.getsize(os.path.join(ROOT, "dashboard", "data.json")) // 1024, "KB")
