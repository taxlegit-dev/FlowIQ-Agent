"""deliver_plan.py - deterministic report delivery for the scheduled runs (no judgement left to the run).

  python scripts/deliver_plan.py plan --mode test-report|daily [--companies id1,id2]
      -> writes logs/deliver_plan.json: the exact emails to send (to, subject, body, attachment file + its base64 file)
         test-report: (the 'MIS report now' run) builds a fresh daily PDF per company and ALWAYS plans one email per company with the PDF attached
         daily: for every undelivered MIS file, per the company's MIS delivery settings:
                email_attachment / email_link -> an email (to the MIS recipients the owner approved in settings.yaml emails.mis_allowed,
                                                 otherwise the owner's inbox)
                drive      -> an entry in drive_uploads (folder = the company's MIS Drive folder: link, id or path)
                save_local -> copied now to the chosen folder (inside Documents) or queued for the Windows agent (any other folder)
      Party-facing email is sent only from the Action Hub after approval; MIS goes only to owner-approved internal addresses.
  python scripts/deliver_plan.py mark-drive <upload_id> <drive_file_id>
      -> marks a planned Drive upload done
  python scripts/deliver_plan.py mark <plan_id> <gmail_message_id>
      -> marks the outbox item(s) of that planned email delivered, with the Gmail id
"""
import argparse, base64, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from common import load_yaml, ROOT, cdir, read_json, write_json, company_ids, company_alias, now

PLAN = os.path.join(ROOT, "logs", "deliver_plan.json")
DASH = (load_yaml("settings.yaml").get("dashboard") or {}).get("url", "")

def b64file(path):
    out = os.path.join(ROOT, "logs", "deliver", os.path.basename(path) + ".b64"); os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(path, "rb") as f, open(out, "w") as g: g.write(base64.b64encode(f.read()).decode())
    return os.path.relpath(out, ROOT).replace("\\", "/")

def mime(f): return "application/pdf" if f.endswith(".pdf") else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

def local_copy(cid, path, rel):
    """Copy a report to the folder chosen in Settings (default: it stays in companies/<id>/reports). A folder inside Documents is
    written now; any other folder is queued for the Windows agent (inbox/mis_exports.json), which copies it within 5 minutes."""
    p = str(path or "").strip()
    if not p or p.replace("\\", "/").rstrip("/") in ("companies/<company>/reports", f"companies/{cid}/reports"): return "kept in companies/<id>/reports"
    import shutil, sources
    dst, how = sources.resolve_local(cid, p, "mis")
    if how == "direct":
        os.makedirs(dst, exist_ok=True); shutil.copy2(os.path.join(ROOT, rel), os.path.join(dst, os.path.basename(rel))); return "copied to " + p
    q = os.path.join(ROOT, "inbox", "mis_exports.json"); Q = read_json(q, {"items": []})
    Q["items"].append({"src": rel, "dst": p.replace("<company>", cid), "queued_at": now()}); write_json(q, Q)
    return "queued for the PC agent: " + p

def plan(mode, companies):
    from action_engine import user_settings, email_lock
    import generate_mis
    lock = email_lock(); emails = []; uploads = []
    for cid in companies:
        S = user_settings(cid); to = S["email"]["test_recipients"]; tag = ""
        ob_path = cdir(cid, "reports", "outbox.json"); ob = read_json(ob_path, {"items": []})
        if mode == "test-report":
            os.environ["MIS_CORE_FONTS"] = "1"   # small attachment that a run can paste into Gmail reliably
            try: pdf = generate_mis.generate(cid, "daily", "pdf")
            finally: os.environ.pop("MIS_CORE_FONTS", None)
            ob = read_json(ob_path, {"items": []})
            item = next((x for x in reversed(ob["items"]) if x["file"].endswith(os.path.basename(pdf))), {})
            emails.append({"id": f"{cid}::test-report", "company": cid, "to": to, "subject": f"{tag}[FlowIQ Automation] {company_alias(cid)} MIS report {now()[:10]}",
                           "body": f"{item.get('summary', company_alias(cid) + ' daily MIS')}\n\nDashboard: {DASH}",
                           "attachment": pdf, "attachment_b64_file": b64file(os.path.join(ROOT, pdf)), "mime": "application/pdf", "outbox_files": [pdf]})
            continue
        dl = S["mis"].get("delivery", ["save_local"]); changed = False
        # MIS is an internal report: it may go to addresses the owner approved in chat (settings.yaml emails.mis_allowed); otherwise the owner's inbox
        mis_to = [r for r in (S["mis"].get("recipients") or []) if r.lower() in lock.get("mis_allowed", [])] or to
        mtag = "" if mis_to != to or S["email"]["mode"] == "live" else tag
        want = [c for c, keys in (("email", ("email_attachment", "email_link")), ("drive", ("drive",)), ("local", ("save_local",))) if any(k in dl for k in keys)]
        if "drive" in want and not str(S["mis"].get("drive_folder") or "").strip(): want.remove("drive")
        for x in ob["items"]:
            if x.get("delivered"): continue
            done = set(x.get("done") or [])
            if "email" in want and "email" not in done:
                att = "email_attachment" in dl
                emails.append({"id": f"{cid}::{x['file']}", "company": cid, "to": mis_to, "subject": f"{mtag}[FlowIQ Automation] {company_alias(cid)} MIS {x['period']} {x['created'][:10]}",
                               "body": f"{x.get('summary','')}\n\nDashboard: {DASH}", "attachment": x["file"] if att else None,
                               "attachment_b64_file": b64file(os.path.join(ROOT, x["file"])) if att else None,
                               "mime": mime(x["file"]), "outbox_files": [x["file"]]})
            if "drive" in want and "drive" not in done:
                uploads.append({"id": f"{cid}::drive::{x['file']}", "company": cid, "folder": str(S["mis"]["drive_folder"]).strip(), "title": os.path.basename(x["file"]),
                                "file": x["file"], "base64_file": b64file(os.path.join(ROOT, x["file"])), "mime": mime(x["file"])})
            if "local" in want and "local" not in done:
                x.setdefault("done", []).append("local"); x["local_copy"] = local_copy(cid, S["mis"].get("local_path"), x["file"]); changed = True
            if set(want) <= set(x.get("done") or []):
                x.update(delivered=True, delivered_to=", ".join(x.get("done_to") or []) or "saved on this PC", delivered_at=now()); changed = True
        if changed: write_json(ob_path, ob)
    write_json(PLAN, {"mode": mode, "planned_at": now(), "emails": emails, "drive_uploads": uploads})
    print(json.dumps({"mode": mode, "emails": [{k: e[k] for k in ("id", "to", "subject", "attachment")} for e in emails],
                      "drive_uploads": [{k: u[k] for k in ("id", "folder", "title")} for u in uploads]}, indent=1))

def mark(pid, gid):
    P = read_json(PLAN); e = next(x for x in P["emails"] if x["id"] == pid); cid = e["company"]
    ob_path = cdir(cid, "reports", "outbox.json"); ob = read_json(ob_path, {"items": []})
    for x in ob["items"]:
        if x["file"] in e["outbox_files"]: _done(cid, x, "email", f"email to {', '.join(e['to'])} (gmail id {gid})")
    write_json(ob_path, ob); e["gmail_id"] = gid; write_json(PLAN, P); print("marked", pid, gid)

def _done(cid, x, ch, to):
    x.setdefault("done", []); x.setdefault("done_to", [])
    if ch not in x["done"]: x["done"].append(ch); x["done_to"].append(to)
    want = [c for c, keys in (("email", ("email_attachment", "email_link")), ("drive", ("drive",)), ("local", ("save_local",)))
            if any(k in (__import__("action_engine").user_settings(cid)["mis"].get("delivery") or []) for k in keys)]
    if set(want) <= set(x["done"]): x.update(delivered=True, delivered_to="; ".join(x["done_to"]), delivered_at=now())

def mark_drive(uid, drive_id):
    P = read_json(PLAN); u = next(x for x in P.get("drive_uploads", []) if x["id"] == uid); cid = u["company"]
    ob_path = cdir(cid, "reports", "outbox.json"); ob = read_json(ob_path, {"items": []})
    for x in ob["items"]:
        if x["file"] == u["file"]: _done(cid, x, "drive", f"Google Drive {u['folder']} (file id {drive_id})")
    write_json(ob_path, ob); u["drive_id"] = drive_id; write_json(PLAN, P); print("marked", uid, drive_id)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd"); ap.add_argument("args", nargs="*"); ap.add_argument("--mode", default="daily"); ap.add_argument("--companies", default="")
    a = ap.parse_args()
    if a.cmd == "plan": plan(a.mode, [c for c in a.companies.split(",") if c] or company_ids())
    elif a.cmd == "mark": mark(a.args[0], a.args[1])
    elif a.cmd == "mark-drive": mark_drive(a.args[0], a.args[1])
