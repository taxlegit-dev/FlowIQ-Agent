"""society_check.py - runs the society use cases on a fixture company and scores them against the dataset's planted answers.

    python tests/society_check.py <legacy_root> <company_id> <answer_key.json> [UC55,UC56,...]
The answer key's use-case numbers are those of the dataset; MAP gives where each planted item is found in the agent."""
import json, os, re, sys, collections, time
MAP = {  # (dataset uc, code) -> (agent uc, subtype)   None subtype = any finding of that use case
    ("UC55", "unidentified_known"): ("UC55", "unidentified_matched"), ("UC55", "unidentified_unknown"): ("UC55", "unidentified_unmatched"),
    ("UC57", "amenity_complimentary_mc"): ("UC57", "amenity_complimentary"),
    ("UC8", "billed_on_carpet_area"): ("UC57", "billed_on_wrong_area"), ("UC8", "gst_not_charged_7500"): ("UC65", "gst_above_limit"),
    ("UC5", "late_payment_surcharge"): ("UC59", "late_payment_surcharge"), ("UC33", "accrual_missing"): ("UC59", "accrual_missing"),
    ("UC61", "guards_billed_not_present"): ("UC61", "billed_not_present"), ("UC61", "hk_billed_not_present"): ("UC61", "billed_not_present"),
    ("UC61", "pf_esi_coverage"): ("UC61", "pf_coverage"), ("UC21", "vendor_related_party"): ("UC62", "vendor_related_party"),
    ("UC24", "capex_in_repairs"): ("UC63", "capex_in_repairs"), ("UC33", "fd_interest_accrual"): ("UC63", "fd_interest_accrual"),
    ("UC6", "rcm_security"): ("UC65", "rcm_security"), ("UC6", "blocked_itc_food"): ("UC65", "blocked_itc_food"),
    # generic agent use cases (not society plug-ins)
    ("UC4", "duplicate_bill_paid"): ("UC4", None), ("UC16", "tds_aggregate_threshold"): ("UC17", None), ("UC16", "tds_short_rate"): ("UC17", None),
    ("UC20", "bank_change_then_paid"): ("UC21", None), ("UC22", "split_below_limit"): ("UC23", None), ("UC26", "cheque_bounce"): ("UC27", None),
    ("UC26", "bank_credit_not_booked"): ("UC27", None), ("UC6", "itc_not_in_2b"): ("UC6", None), ("UC33", "prepaid_expensed"): ("UC33", None),
}


def main(root, cid, key, only=None):
    sys.path.insert(0, os.path.join(root, "scripts")); os.chdir(root)
    import yaml
    os.makedirs(os.path.join(root, "config", "companies", cid), exist_ok=True)
    ucs = [f"UC{i}" for i in range(55, 66)]
    yaml.safe_dump({"use_cases": {u: {"enabled": True} for u in ucs}}, open(os.path.join(root, "config", "companies", cid, "rules.yaml"), "w"))
    import run_usecases as RU, usecases as UCP, common
    common._RULES.clear() if hasattr(common, "_RULES") else None
    R = common.rules(cid); D = RU.load(cid); F = RU.Findings(cid, R); ctx = UCP.Ctx(cid, R, {})
    mods = UCP.discover(); status = {}
    for u in (only or ucs):
        if u not in mods: status[u] = "NOT BUILT"; continue
        t = time.time(); b = len(F.rows)
        try: note = mods[u].detect(D, F, ctx); status[u] = f"{len(F.rows) - b} findings in {time.time() - t:.1f}s {note or ''} {F.status.get(u + '_missing', '')}"
        except Exception as e:
            import traceback; status[u] = "ERROR " + traceback.format_exc()[-1500:]
    for u, s in status.items(): print(u, s)
    rows = F.rows
    sub = lambda r: (re.search(r"subtype=([^;]*)", r["extra"]) or [None, ""])[1]
    flat = lambda r: (re.search(r"flat=([^;]*)", r["extra"]) or [None, ""])[1]
    got = collections.defaultdict(list)
    for r in rows: got[(r["use_case"], sub(r))].append(r)
    L = json.load(open(key)); res = collections.Counter(); miss = []
    for p in L:
        uc, code = MAP.get((p["uc"], p["code"]), (p["uc"], p["code"]))
        if only and uc not in only: continue
        if uc not in ucs: res["generic (" + uc + ")"] += 1; continue
        cand = got.get((uc, code), [])
        fl = p.get("flat") or ""
        ok = any(flat(r) == fl or fl in r["title"] for r in cand) if fl else bool(cand)
        res["found" if ok else "missed"] += 1
        if not ok: miss.append((uc, code, p.get("party"), p.get("amount"), p.get("why", "")[:90]))
    print(dict(res))
    for m in miss: print("  MISSED", m)
    planted = {(MAP.get((p["uc"], p["code"]), (p["uc"], p["code"])) + (p.get("flat") or "",)) for p in L}
    extra = [r for r in rows if (r["use_case"], sub(r), flat(r)) not in planted and (r["use_case"], sub(r), "") not in planted]
    print(f"{len(rows)} findings; {len(extra)} beyond the planted items")
    by = collections.Counter((r["use_case"], sub(r)) for r in rows)
    for k, v in sorted(by.items()): print("  ", k, v)
    json.dump(rows, open(os.path.join(root, "companies", cid, "society_findings.json"), "w"), default=str, indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4].split(",") if len(sys.argv) > 4 else None)
