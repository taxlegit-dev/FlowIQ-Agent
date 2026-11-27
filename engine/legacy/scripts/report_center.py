"""report_center.py - the downloadable reports, built at every run and offered on the dashboard (Download reports menu).

One REGISTRY entry per report. To add a report later, add an entry whose builder(cid, path) writes the file and returns a
short 'covers' label - nothing else changes: build_dashboard copies whatever is in the manifest and the dashboard lists it.

Output per company:  companies/<id>/reports/download/<report id>.<ext>  +  manifest.json
(id, title, group, period, format, file, filename, built_at, covers, ok, error). Building a download never queues an email:
delivery by email / Drive stays with generate_mis.run_due and Settings > Reports.
Usage: python scripts/report_center.py [<company_id>|all] [report id ...]
"""
import os, sys, traceback
sys.path.insert(0, os.path.dirname(__file__))
from common import cdir, write_json, read_json, now, TODAY, company_ids, company_alias, safe_name, log


def _mis(period):
    def b(cid, path):
        import generate_mis
        generate_mis.generate(cid, period, "pdf", path=path, outbox=False)
        import datetime as dt
        G = generate_mis.gather(cid, period)
        f = lambda s: dt.date.fromisoformat(s[:10]).strftime("%d-%b-%Y") if s else ""
        a, z = f(G["ch"].get("from") or ""), f(G["ch"].get("to") or "")
        return f"{a} to {z}" if a else f"up to {z}"
    return b


def _actionable(period):
    def b(cid, path):
        import actionable_report
        return actionable_report.build(cid, period, path)[1]
    return b


def _action_pdf(period):
    def b(cid, path):
        import cfo_action_report
        return cfo_action_report.build([cid], period, path)[1]
    return b


def _impact_xlsx(cid, path):
    import impact_report_xlsx
    return impact_report_xlsx.build(cid, path)[1]


REGISTRY = [
    {"id": "mis_daily", "title": "MIS report - Daily", "group": "MIS report (PDF)", "period": "daily", "format": "pdf", "builder": _mis("daily")},
    {"id": "mis_weekly", "title": "MIS report - Weekly", "group": "MIS report (PDF)", "period": "weekly", "format": "pdf", "builder": _mis("weekly")},
    {"id": "mis_monthly", "title": "MIS report - Monthly", "group": "MIS report (PDF)", "period": "monthly", "format": "pdf", "builder": _mis("monthly")},
    {"id": "impact_report", "title": "Impact report (choose the period inside)", "group": "Impact report (Excel)", "period": "any", "format": "xlsx", "builder": _impact_xlsx},
    {"id": "action_report_weekly", "title": "Action report - Weekly", "group": "Action report (PDF)", "period": "weekly", "format": "pdf", "builder": _action_pdf("weekly")},
    {"id": "action_report_monthly", "title": "Action report - Monthly", "group": "Action report (PDF)", "period": "monthly", "format": "pdf", "builder": _action_pdf("monthly")},
    {"id": "actionable_weekly", "title": "Actionable report - Weekly", "group": "Actionable report (Excel)", "period": "weekly", "format": "xlsx", "builder": _actionable("weekly")},
    {"id": "actionable_monthly", "title": "Actionable report - Monthly", "group": "Actionable report (Excel)", "period": "monthly", "format": "xlsx", "builder": _actionable("monthly")},
]


def build_all(cid, only=None):
    out_dir = cdir(cid, "reports", "download"); os.makedirs(out_dir, exist_ok=True)
    man = read_json(os.path.join(out_dir, "manifest.json"), {"reports": []})
    old = {r["id"]: r for r in man.get("reports", [])}
    rows = []
    for R in REGISTRY:
        if only and R["id"] not in only:
            if R["id"] in old: rows.append(old[R["id"]])
            continue
        fn = f"{R['id']}.{R['format']}"; path = os.path.join(out_dir, fn)
        nice = f"{safe_name(company_alias(cid))}_{R['title'].replace(' - ', '_').replace(' ', '_')}_{TODAY.isoformat()}.{R['format']}"
        row = {k: R[k] for k in ("id", "title", "group", "period", "format")}
        row.update(file=fn, filename=nice, built_at=now())
        try:
            row["covers"] = R["builder"](cid, path) or ""
            row["ok"] = os.path.exists(path) and os.path.getsize(path) > 0
            if not row["ok"]: row["error"] = "the file was not written"
        except Exception as e:                     # one report failing never stops the others; the last good file stays
            row.update(ok=os.path.exists(path), error=str(e)[:300], covers=old.get(R["id"], {}).get("covers", ""))
            if row["ok"]: row["built_at"] = old.get(R["id"], {}).get("built_at", row["built_at"])
            log(f"report {R['id']} failed: {e}\n{traceback.format_exc()[-500:]}", cid)
        rows.append(row)
    write_json(os.path.join(out_dir, "manifest.json"), {"company": cid, "built_at": now(), "reports": rows})
    return [(r["id"], "ok" if r.get("ok") else "FAILED", r.get("error", "")) for r in rows]


if __name__ == "__main__":
    cos = company_ids() if len(sys.argv) < 2 or sys.argv[1] == "all" else [sys.argv[1]]
    for c in cos: print(c, build_all(c, set(sys.argv[2:]) or None))
