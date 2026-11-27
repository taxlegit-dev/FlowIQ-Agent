"""daily_run.py - processes what the Windows agent fetched, in the agreed order:
 (1) update stored data  (2) re-run the use-case rules (UC1-UC5 + plug-ins in scripts/usecases/)  (3) check open actions against Tally, close confirmed ones,
 add to Realised  (4) save the derived snapshot  (5) refresh the dashboard bundle  (6) generate reports that are due  (7) build the Download reports files (report_center).
Each step can be run alone (keeps every call short):  python scripts/daily_run.py --step commit|rules|review|actions|evidence|dashboard|mis|reports|all
The 'review' step lists the new findings for the mandatory Claude Cowork review (scripts/finding_review.py); 'actions' prepares
actions ONLY for findings Claude has reviewed and kept - unreviewed findings are held back, never shown or sent.
Idempotent: a staging fetch is committed once (state/processed.json); running twice changes nothing.
"""
import argparse, glob, json, os, sys, traceback
sys.path.insert(0, os.path.dirname(__file__))
from common import ROOT, cdir, read_json, write_json, read_csv, now, TODAY, company_ids, log, fnum

def pending_stages(cid):
    done = set(read_json(cdir(cid, "state", "processed.json"), {"runs": []})["runs"])
    out = []
    for d in sorted(glob.glob(os.path.join(cdir(cid, "staging"), "2*"))):
        m = read_json(os.path.join(d, "manifest.json"))
        if m and os.path.basename(d) not in done and m.get("status") in ("SUCCESS", "PARTIAL"): out.append((d, m))
    return out

def reconcile(cid, run):
    """Full-sync reconciliation summary (Tally is the source of truth; stored data was corrected by the commit)."""
    import pandas as pd
    month = TODAY.strftime("%Y-%m"); h = read_json(cdir(cid, "state", "data_health.json"))
    c = (run.get("counts") or {}).get("vouchers", {})
    fails = [x for x in h.get("checks", []) if x["status"] == "FAIL"]
    adj = c.get("new", 0) + c.get("modified", 0) + c.get("cancelled", 0) + c.get("suspected_deleted", 0)
    status = "FAIL" if fails else ("PASS WITH ADJUSTMENTS" if adj else "PASS")
    summ = {"month": month, "run_at": now(), "run_id": run["run_id"], "status": status, "counts": c,
            "checks": [{k: x[k] for k in ("check", "status", "detail")} for x in h.get("checks", [])]}
    write_json(cdir(cid, "sync", "reconciliation", month, "recon_summary.json"), summ)
    ch = read_csv(cdir(cid, "sync", "changes_log.csv"))
    if not ch.empty: ch[ch["sync_run_id"] == run["run_id"]].to_csv(cdir(cid, "sync", "reconciliation", month, "recon_details.csv"), index=False)
    with open(cdir(cid, "sync", "reconciliation", month, "recon_report.md"), "w", encoding="utf-8") as f:
        f.write(f"# Full-sync reconciliation {month}\n\nStatus: **{status}**\n\nChanges applied (Tally is the source of truth): {json.dumps(c)}\n\n" +
                "\n".join(f"- {x['status']} {x['check']}: {x['detail']}" for x in summ["checks"]))
    return status

def step_commit(cid):
    from detect_changes import commit
    res = []
    for d, m in pending_stages(cid):
        rt = m.get("run_type", "incremental"); rt = "full" if rt in ("full", "month_end") else "incremental"
        run = commit(cid, d, rt)
        st = read_json(cdir(cid, "state", "processed.json"), {"runs": []})
        st["runs"].append(os.path.basename(d)); write_json(cdir(cid, "state", "processed.json"), st)   # a fetch is immutable: never retried
        if rt == "full" and run["status"] != "FAILED":
            run["reconciliation_status"] = reconcile(cid, run)
        res.append({"run": os.path.basename(d), "type": rt, "status": run["status"], "counts": (run.get("counts") or {}).get("vouchers", {}),
                    "reconciliation": run.get("reconciliation_status", "n/a"), "errors": run.get("errors", [])})
    ps = read_json(os.path.join(ROOT, "logs", "process_state.json"), {})
    ps[cid] = {"processed_at": now(), "new_runs": res, "no_new_data": not res}
    write_json(os.path.join(ROOT, "logs", "process_state.json"), ps)
    return res

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--step", default="all"); ap.add_argument("--company")
    ap.add_argument("--reports", help="reports step only: comma-separated report ids (report_center.REGISTRY), to split a long build"); a = ap.parse_args()
    cos = [a.company] if a.company else company_ids()
    steps = ["commit", "rules", "review", "actions", "dashboard", "mis", "reports"] if a.step == "all" else [a.step]
    summary = read_json(os.path.join(ROOT, "logs", "run_summary.json"), {})
    for cid in cos:                       # one company failing never stops the others
        summary[cid] = summary.get(cid, {})
        for s in steps:
            try:
                if s == "commit": print("commit", step_commit(cid))
                elif s == "rules":
                    import run_usecases; run_usecases.run(cid)
                    try:
                        import data_inventory; data_inventory.build(cid)       # what Tally has for each use case (never blocks)
                    except Exception as e_: log(f"data inventory skipped: {e_}", cid)
                elif s == "review":
                    import finding_review; finding_review.pending(cid)
                elif s == "actions":
                    import action_engine; action_engine.run(cid)
                elif s == "evidence":
                    import evidence_index; print(cid, len(evidence_index.build(cid)), "evidence files indexed")
                elif s == "mis":
                    import generate_mis; print(generate_mis.run_due(cid))
                elif s == "reports":                # the dashboard's Download reports files (report_center.REGISTRY)
                    import report_center; print(cid, report_center.build_all(cid, set(a.reports.split(",")) if a.reports else None))
                summary[cid][s] = {"status": "ok", "at": now()}
            except Exception as e:
                summary[cid][s] = {"status": "FAILED", "error": str(e)[:300], "at": now()}
                log(f"step {s} FAILED: {e}\n{traceback.format_exc()[-600:]}", cid); print(f"{cid} {s} FAILED: {e}")
    write_json(os.path.join(ROOT, "logs", "run_summary.json"), summary)
    if "dashboard" in steps:
        import build_dashboard; build_dashboard.build(); print("dashboard bundle rebuilt")

if __name__ == "__main__":
    main()
