"""settings_sync.py - applies settings saved in the dashboard (shared store) to this PC.

The dashboard saves each company's settings to the store document settings/<company id made safe> and the shared Tally
sync times to settings/_global. The Claude run exports the store collection `settings` with ArtifactData (out_dir) and runs:

  python scripts/settings_sync.py apply <export folder> [--companies a,b]

It writes, only when something actually changed:
  config/companies/<company>/settings.json   roles, contacts (incl. manual contacts), evidence sources, MIS   (never the email lock)
  config/user_settings.json > sync           Tally sync times, read by the Windows agent
The report also gives `daily_task_cron`: when Claude's daily processing task should run (45 minutes after the daily sync
time). The run compares it with the daily task's schedule and moves the task if they differ (RUNBOOK step 1).
  config/whatsapp.json                       Settings > WhatsApp (store doc settings/_whatsapp): provider, template, owner's numbers,
                                             API URL / campaign / phone number ID. Never the key, send_mode or live companies.
and logs every change to logs/settings_applied.jsonl. Problems (e.g. an invalid Drive link) are reported, not hidden.
"""
import glob, json, os, re, sys
sys.path.insert(0, os.path.dirname(__file__))
from common import ROOT, company_ids, read_json, write_json, now
import sources as SRC

KEYS = ("roles", "contacts", "evidence_sources", "mis")          # per company; email is global and never taken from the store
def safe_id(cid): return re.sub(r"[^A-Za-z0-9_-]", "_", cid)

def _clean(s):
    out = {k: s[k] for k in KEYS if k in s}
    if "contacts" in out:
        c = dict(out["contacts"]); ov = c.get("overrides") or {}
        clean = {}
        for p, d in ov.items():
            d = {k: str(v).strip() for k, v in (d or {}).items() if k in ("person", "email", "mobile", "cc", "status")}
            if d.get("email") or d.get("mobile"): clean[p] = dict(d, status="Confirmed")
        c["overrides"] = clean; out["contacts"] = c
    if "evidence_sources" in out:
        out["evidence_sources"] = [{k: v for k, v in x.items() if not k.startswith("_")} for x in out["evidence_sources"] if isinstance(x, dict)]
    if "mis" in out:
        m = out["mis"]; m["frequency"] = [x for x in m.get("frequency", []) if x in ("daily", "weekly", "monthly")]
        m["format"] = m.get("format") if m.get("format") in ("pdf", "xlsx") else "pdf"
    return out

def _doc(p):
    d = read_json(p, {}); return d.get("data", d) if isinstance(d, dict) else {}

def apply(folder, cids=None):
    folder = os.path.join(folder, "settings") if os.path.isdir(os.path.join(folder, "settings")) else folder
    docs = {os.path.splitext(os.path.basename(p))[0]: _doc(p) for p in glob.glob(os.path.join(folder, "*.json"))}
    report = {"at": now(), "companies": {}, "sync": "unchanged", "problems": []}
    for cid in (cids or company_ids()):
        d = docs.get(safe_id(cid))
        if not d or not isinstance(d.get("settings"), dict):
            report["companies"][cid] = "no saved settings in the dashboard (file settings kept)"; continue
        if d.get("company") and d["company"] != cid:
            report["problems"].append(f"{cid}: store document belongs to {d['company']} - skipped"); continue
        new = _clean(d["settings"]); path = os.path.join(ROOT, "config", "companies", cid, "settings.json")
        old = read_json(path, {}); merged = dict(old); merged.update(new)
        for s in merged.get("evidence_sources", []):
            e = SRC.validate(s)
            if e: report["problems"].append(f"{cid} source '{s.get('name')}': " + "; ".join(e))
        if {k: old.get(k) for k in KEYS} == {k: merged.get(k) for k in KEYS}:
            report["companies"][cid] = "unchanged"; continue
        changed = [k for k in KEYS if old.get(k) != merged.get(k)]
        write_json(path, merged)
        report["companies"][cid] = "updated: " + ", ".join(changed) + f" (saved {d.get('saved_at','')} by {d.get('by','')})"
    g = docs.get("_global")
    if g and isinstance(g.get("sync"), dict):
        up = os.path.join(ROOT, "config", "user_settings.json"); cur = read_json(up, {})
        sy = {k: g["sync"][k] for k in ("incremental_time", "full_day", "full_time", "timezone") if k in g["sync"]}
        if not re.fullmatch(r"\d{1,2}:\d{2}", str(sy.get("incremental_time", "12:30"))) or not re.fullmatch(r"\d{1,2}:\d{2}", str(sy.get("full_time", "12:30"))):
            report["problems"].append("sync times not in HH:MM - not applied")
        elif {**cur.get("sync", {}), **sy} != cur.get("sync", {}):
            cur["sync"] = {**cur.get("sync", {}), **sy}; write_json(up, cur); report["sync"] = "updated: " + json.dumps(sy)
    us = read_json(os.path.join(ROOT, "config", "user_settings.json"), {}).get("sync", {}) or {}   # daily processing = sync time + 45 min
    t = str(us.get("incremental_time") or "12:30")
    if re.fullmatch(r"\d{1,2}:\d{2}", t):
        h, m = map(int, t.split(":")); tot = (h * 60 + m + 45) % (24 * 60)
        report["daily_task_cron"] = f"CRON_TZ={us.get('timezone') or 'Asia/Kolkata'} {tot % 60} {tot // 60} * * *"
        report["daily_task_time"] = f"{tot // 60:02d}:{tot % 60:02d}"
    w = docs.get("_whatsapp")                                    # Settings > WhatsApp (optional; global, all companies)
    if w and isinstance(w.get("whatsapp"), dict):
        try:
            import whatsapp_send as WA
            ch, pr = WA.apply_dashboard(w)
            report["whatsapp"] = ("updated: " + ", ".join(ch) + f" (saved {w.get('saved_at','')} by {w.get('by','')})") if ch else ("not applied" if pr else "unchanged")
            report["problems"] += ["WhatsApp: " + x for x in pr]
        except Exception as e: report["problems"].append(f"WhatsApp settings not applied: {e}")
    with open(os.path.join(ROOT, "logs", "settings_applied.jsonl"), "a", encoding="utf-8") as f: f.write(json.dumps(report, ensure_ascii=False) + "\n")
    return report

if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2 or a[0] != "apply": print(__doc__); sys.exit(2)
    cids = a[a.index("--companies") + 1].split(",") if "--companies" in a else None
    print(json.dumps(apply(a[1], cids), indent=1, ensure_ascii=False))
