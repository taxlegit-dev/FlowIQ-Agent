"""sources.py - evidence and contact data sources (Settings > C. Evidence and data sources).

Four kinds of source, each saved per company in config/companies/<company>/settings.json > evidence_sources:
  local_folder  - a folder on the PC. Paths inside Documents are read directly; any other folder (D:\\Invoices,
                  C:\\Users\\<you>\\Desktop\\Bills ...) is copied by the Windows agent into evidence/_inbox/<source>/ every 5 minutes.
  gmail         - a Gmail search. The Claude run saves each matching email as text into evidence/_inbox/<source>/.
  google_drive  - a Drive folder link (or path). The Claude run saves each file's text (Docs, PDFs, Word) / CSV (Sheets).
  google_sheet  - a Google Sheet link. The Claude run saves the sheet as CSV (registers: contacts, vendor terms, POD log ...).

Standard library only (the Windows agent imports this file).

CLI (used by the Claude run, see docs/RUNBOOK_CLAUDE.md step 3b):
  python scripts/sources.py check [company]                     validate every source; print problems
  python scripts/sources.py plan --companies a,b                 write logs/collect_plan.json (what to collect, where, what is already saved)
  python scripts/sources.py put <company> "<source>" "<file name>" [--id ITEM_ID]   < text on stdin  - save one collected item
  python scripts/sources.py done <company> "<source>" ok|error ["note"]              - record the collection result
  python scripts/sources.py status [company]                    write evidence/sources_status.json (shown in the dashboard)
  python scripts/sources.py mirror                              copy local folders outside Documents (the Windows agent runs this)
"""
import datetime as dt, json, os, re, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
KINDS = ("local_folder", "gmail", "google_drive", "google_sheet")
FILE_EXT = (".pdf", ".docx", ".doc", ".txt", ".csv", ".eml", ".msg", ".xlsx", ".xls", ".md", ".json", ".html", ".htm", ".jpg", ".jpeg", ".png")
MAX_ITEMS = 200            # per source per run
MAX_TEXT = 40000           # characters saved per collected item
MIRROR_MAX_FILES = 3000
MIRROR_MAX_BYTES = 25 * 1024 * 1024


def _now():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None).isoformat(timespec="seconds")   # India time, like the rest of the dashboard
    except Exception:
        return dt.datetime.now().isoformat(timespec="seconds")
def safe(n): return re.sub(r"[^A-Za-z0-9._-]+", "_", str(n or "")).strip("_")[:80] or "source"
def cdir(cid, *p): return os.path.join(ROOT, "companies", cid, *p)
def jread(p, d=None):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return {} if d is None else d
def jwrite(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f: json.dump(o, f, indent=2, ensure_ascii=False)
    os.replace(p + ".tmp", p)


# ------------------------------------------------------------------ settings access (stdlib; mirrors action_engine.user_settings for sources)
def config_cid(cid):
    """Sandbox / regression copies (folders starting with _) use their source company's settings."""
    if cid.startswith("_"):
        try: return open(os.path.join(ROOT, "companies", cid, "source_company.txt"), encoding="utf-8").read().strip() or cid
        except Exception: return cid
    return cid

DEFAULT_SOURCES = [{"name": "Evidence folder on this PC", "kind": "local_folder", "types": [], "path": "companies/<company>/evidence/real",
                    "query": "", "days": 90, "url": "", "label": "Real", "enabled": True}]

def company_sources(cid, include_contact_sheet=True):
    s = jread(os.path.join(ROOT, "config", "companies", config_cid(cid), "settings.json"), {})
    src = s.get("evidence_sources")
    src = [dict(x) for x in (src if isinstance(src, list) else DEFAULT_SOURCES)]
    cs = ((s.get("contacts") or {}).get("sheet_path") or "").strip()
    if include_contact_sheet and cs.lower().startswith("http") and not any((x.get("url") or "") == cs for x in src):
        # a Google Sheet link typed into Settings > B. Contacts works as a contact-list source
        src.append({"name": "Contact sheet (Settings B)", "kind": "google_sheet", "types": ["contacts"], "url": cs, "label": "Real", "enabled": True, "_from": "contacts.sheet_path"})
    # folders added in the FlowIQ agent (any name, anywhere on the PC): the agent copies them into evidence/_sources/<id>/ and
    # evidence_intake.py classifies each file; the index takes their type and status from there
    reg = jread(os.path.join(ROOT, "companies", cid, "evidence", "_sources", "sources.json"), {}).get("sources", [])
    for a in reg if isinstance(reg, list) else []:
        if a.get("id") and not any(x.get("source_id") == a["id"] for x in src):
            src.append({"name": a.get("label") or a["id"], "kind": "local_folder", "types": [], "path": f"companies/<company>/evidence/_sources/{a['id']}",
                        "label": "Real", "enabled": True, "source_id": a["id"], "intake": True, "original_path": a.get("path", "")})
    for x in src:
        x["kind"] = x.get("kind") if x.get("kind") in KINDS else "local_folder"
        x["name"] = x.get("name") or x["kind"]
        x["types"] = x.get("types") or ([x["type"]] if x.get("type") and x.get("type") != "all" else [])
    return src


# ------------------------------------------------------------------ links and paths
def drive_ref(url):
    """Drive folder link / id / path -> {'id': ...} or {'path': 'A/B'}; None if empty."""
    u = (url or "").strip()
    if not u: return None
    m = re.search(r"/folders/([A-Za-z0-9_-]{10,})", u) or re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", u)
    if m: return {"id": m.group(1)}
    if re.fullmatch(r"[A-Za-z0-9_-]{25,}", u): return {"id": u}
    if u.startswith("http"): return {"error": "this is not a Drive folder link - open the folder in Drive and copy the address (it contains /folders/)"}
    return {"path": u.strip("/\\").replace("\\", "/")}

def sheet_ref(url):
    u = (url or "").strip()
    if not u: return None
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", u)
    if m:
        g = re.search(r"[#&?]gid=(\d+)", u)
        return {"id": m.group(1), "gid": g.group(1) if g else ""}
    if re.fullmatch(r"[A-Za-z0-9_-]{30,}", u): return {"id": u, "gid": ""}
    return {"error": "this is not a Google Sheet link - open the sheet and copy the address (it contains /spreadsheets/d/)"}

def is_windows_path(p): return bool(re.match(r"^[A-Za-z]:[\\/]", p or "")) or (p or "").startswith("\\\\")

def _find_documents(start):
    """The Documents folder that contains the install (ROOT = <Documents>/FlowIQ/Automation); None if there is none."""
    d = os.path.abspath(start)
    while True:
        p = os.path.dirname(d)
        if p == d: return None
        if os.path.basename(p).lower() == "documents": return p
        d = p

def documents_root():
    if os.environ.get("FA_DOCS_ROOT"): return os.environ["FA_DOCS_ROOT"]   # set by scripts/fastrun.sh (processing on the fast local copy)
    return _find_documents(ROOT)

def inbox_dir(cid, s): return cdir(cid, "evidence", "_inbox", safe(s.get("name")))

def resolve_local(cid, path, name="source"):
    """-> (folder to read, how). how = direct | mirror (the Windows agent copies it into the inbox)."""
    p = (path or "").strip().strip('"').replace("<company>", cid)
    if not p: return None, "empty"
    if os.name == "nt":
        full = p if os.path.isabs(p) else os.path.join(ROOT, p)
        return os.path.normpath(full), "direct"
    if is_windows_path(p):
        parts = re.split(r"[\\/]+", p)
        low = [x.lower() for x in parts]
        dr = documents_root()
        if dr and "documents" in low:                      # the PC's Documents folder is visible here: read it directly
            rest = parts[low.index("documents") + 1:]
            return os.path.join(dr, *rest), "direct"
        return inbox_dir(cid, {"name": name}), "mirror"     # any other folder: the Windows agent copies it into the inbox
    full = p if os.path.isabs(p) else os.path.join(ROOT, p.replace("\\", "/"))
    return os.path.normpath(full), "direct"


# ------------------------------------------------------------------ validation
def validate(s):
    """Problems that stop a source from working (shown in the dashboard and by `check`)."""
    k, e = s.get("kind"), []
    if not (s.get("name") or "").strip(): e.append("give the source a name")
    if k == "local_folder":
        if not (s.get("path") or "").strip(): e.append("enter a folder path")
    elif k == "gmail":
        q = (s.get("query") or "").strip()
        if not q: e.append("enter a Gmail search, e.g. from:@acme.com has:attachment")
        elif q.startswith("http"): e.append("type a Gmail search, not a link")
        try:
            d = int(s.get("days") or 90)
            if not 1 <= d <= 730: e.append("look-back days must be 1-730")
        except Exception: e.append("look-back days must be a number")
    elif k == "google_drive":
        r = drive_ref(s.get("url"))
        if not r: e.append("paste the Drive folder link")
        elif r.get("error"): e.append(r["error"])
    elif k == "google_sheet":
        r = sheet_ref(s.get("url"))
        if not r: e.append("paste the Google Sheet link")
        elif r.get("error"): e.append(r["error"])
    else: e.append("unknown kind " + str(k))
    return e


# ------------------------------------------------------------------ collection plan (cloud sources, run by Claude)
def companies_in_scope(arg=None):
    if arg: return [c.strip() for c in arg.split(",") if c.strip()]
    sys.path.insert(0, HERE)
    try:
        from common import company_ids; return company_ids()
    except Exception:
        return [d for d in sorted(os.listdir(os.path.join(ROOT, "companies"))) if not d.startswith("_")]

def plan(cids):
    out = {"planned_at": _now(), "max_items_per_source": MAX_ITEMS, "max_text_chars": MAX_TEXT, "companies": []}
    for cid in cids:
        rows = []
        for s in company_sources(cid):
            if s.get("enabled") is False or s["kind"] == "local_folder": continue
            errs = validate(s); d = inbox_dir(cid, s)
            seen = jread(os.path.join(d, "_seen.json"), {}).get("ids", [])
            r = {"name": s["name"], "kind": s["kind"], "label": s.get("label", "Real"), "types": s["types"],
                 "save_to": os.path.relpath(d, ROOT).replace("\\", "/"), "already_saved_ids": seen[-2000:], "problems": errs}
            if s["kind"] == "gmail":
                days = int(s.get("days") or 90)
                r["gmail_query"] = f"({s.get('query','').strip()}) newer_than:{days}d"
            elif s["kind"] == "google_drive": r["drive"] = drive_ref(s.get("url"))
            elif s["kind"] == "google_sheet": r["sheet"] = sheet_ref(s.get("url"))
            rows.append(r)
        out["companies"].append({"company": cid, "sources": rows})
    jwrite(os.path.join(ROOT, "logs", "collect_plan.json"), out)
    return out

def _find_source(cid, name):
    for s in company_sources(cid):
        if s["name"] == name: return s
    raise SystemExit(f"no source named {name!r} for {cid}")

def put(cid, name, fname, text, item_id=""):
    s = _find_source(cid, name); d = inbox_dir(cid, s); os.makedirs(d, exist_ok=True)
    base = safe(os.path.splitext(fname)[0])[:70]; ext = os.path.splitext(fname)[1].lower()
    if ext not in (".txt", ".csv", ".md", ".json", ".html"): base, ext = base + (ext.replace(".", "_") if ext else ""), ".txt"
    p = os.path.join(d, base + ext)
    with open(p, "w", encoding="utf-8") as f: f.write(text[:MAX_TEXT])
    sj = os.path.join(d, "_seen.json"); seen = jread(sj, {"ids": []})
    if item_id and item_id not in seen["ids"]: seen["ids"].append(item_id)
    seen["last_saved_at"] = _now(); jwrite(sj, seen)
    return os.path.relpath(p, ROOT)

def done(cid, name, status, note=""):
    s = _find_source(cid, name); d = inbox_dir(cid, s); os.makedirs(d, exist_ok=True)
    files = [f for f in os.listdir(d) if not f.startswith("_")]
    jwrite(os.path.join(d, "_status.json"), {"at": _now(), "status": status, "note": note, "files": len(files)})


# ------------------------------------------------------------------ status for the dashboard
def status(cid):
    out = []
    for i, s in enumerate(company_sources(cid)):
        errs = validate(s); row = {"index": i, "name": s["name"], "kind": s["kind"], "label": s.get("label", "Real"), "enabled": s.get("enabled") is not False,
                                   "problems": errs, "files": 0, "last": "", "state": "", "detail": "", "from_contacts": bool(s.get("_from"))}
        if s["kind"] == "local_folder":
            folder, how = resolve_local(cid, s.get("path"), s["name"])
            if how == "mirror":
                ms = jread(os.path.join(folder, "_mirror.json"), {})
                row.update(last=ms.get("at", ""), detail=f"copied by the Tally agent from {s.get('path')}" + (f" - {ms['error']}" if ms.get("error") else ""))
                row["state"] = "error" if ms.get("error") else ("ok" if ms else "waiting for the Tally agent (runs every 5 minutes)")
            elif folder and os.path.isdir(folder):
                row.update(state="ok", detail="read directly from " + s.get("path", ""))
            else:
                row.update(state="error", detail="folder not found: " + str(s.get("path")))
        else:
            folder = inbox_dir(cid, s); st = jread(os.path.join(folder, "_status.json"), {})
            row.update(last=st.get("at", ""), state=(st.get("status") or "waiting for the next Claude run"), detail=st.get("note", ""))
        if folder and os.path.isdir(folder):
            n = 0
            for _r, _d, fs in os.walk(folder):
                n += sum(1 for f in fs if not f.startswith(("_", "README")))
            row["files"] = n
        if errs: row["state"] = "error"; row["detail"] = "; ".join(errs)
        out.append(row)
    jwrite(cdir(cid, "evidence", "sources_status.json"), {"at": _now(), "sources": out})
    return out


# ------------------------------------------------------------------ Windows agent: mirror local folders the processing shell cannot see
def mirror(log=print):
    if os.name != "nt": return 0
    base = os.path.join(ROOT, "config", "companies"); total = 0
    docs = os.path.normcase(_find_documents(ROOT) or os.path.dirname(ROOT))
    for cid in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        if not os.path.isdir(os.path.join(ROOT, "companies", cid)): continue
        for s in company_sources(cid, include_contact_sheet=False):
            if s["kind"] != "local_folder" or s.get("enabled") is False: continue
            src, _ = resolve_local(cid, s.get("path"), s["name"])
            if not src or os.path.normcase(src).startswith(docs + os.sep): continue      # inside Documents: read directly
            dst = inbox_dir(cid, s); os.makedirs(dst, exist_ok=True); st = {"at": _now(), "source": src, "copied": 0, "files": 0}
            if not os.path.isdir(src):
                st["error"] = "folder not found on this PC: " + src; jwrite(os.path.join(dst, "_mirror.json"), st); continue
            keep = set()
            try:
                for r, _d, fs in os.walk(src):
                    for f in fs:
                        if not f.lower().endswith(FILE_EXT): continue
                        sp = os.path.join(r, f)
                        try:
                            if os.path.getsize(sp) > MIRROR_MAX_BYTES: continue
                        except OSError: continue
                        rel = os.path.relpath(sp, src); dp = os.path.join(dst, rel); keep.add(os.path.normcase(dp))
                        if len(keep) > MIRROR_MAX_FILES: raise StopIteration
                        if not os.path.exists(dp) or os.path.getmtime(dp) < os.path.getmtime(sp) or os.path.getsize(dp) != os.path.getsize(sp):
                            os.makedirs(os.path.dirname(dp), exist_ok=True); shutil.copy2(sp, dp); st["copied"] += 1
            except StopIteration:
                st["error"] = f"more than {MIRROR_MAX_FILES} files - only the first {MIRROR_MAX_FILES} are used"
            for r, _d, fs in os.walk(dst):                       # files deleted at the source are removed from the copy
                for f in fs:
                    p = os.path.join(r, f)
                    if not f.startswith("_") and os.path.normcase(p) not in keep:
                        try: os.remove(p)
                        except OSError: pass
            st["files"] = len(keep); total += st["copied"]
            jwrite(os.path.join(dst, "_mirror.json"), st)
            if st["copied"]: log(f"sources: copied {st['copied']} file(s) from {src} for {cid}")
    return total


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: print(__doc__); sys.exit(0)
    cmd = a[0]
    if cmd == "check":
        bad = 0
        for cid in companies_in_scope(a[1] if len(a) > 1 else None):
            for s in company_sources(cid):
                e = validate(s); bad += bool(e)
                print(f"{cid} | {s['kind']:<12} | {s['name']}: {'OK' if not e else 'PROBLEM - ' + '; '.join(e)}")
        sys.exit(1 if bad else 0)
    elif cmd == "plan":
        c = a[a.index("--companies") + 1] if "--companies" in a else None
        p = plan(companies_in_scope(c)); print(json.dumps(p, indent=1, ensure_ascii=False)[:6000])
    elif cmd == "put":
        cid, name, fname = a[1], a[2], a[3]; iid = a[a.index("--id") + 1] if "--id" in a else ""
        print("saved", put(cid, name, fname, sys.stdin.read(), iid))
    elif cmd == "done":
        done(a[1], a[2], a[3], a[4] if len(a) > 4 else ""); print("recorded")
    elif cmd == "status":
        for cid in companies_in_scope(a[1] if len(a) > 1 else None):
            for r in status(cid): print(cid, "|", r["kind"], "|", r["name"], "|", r["state"], "|", r["files"], "files |", r["detail"])
    elif cmd == "mirror":
        print("copied", mirror())
    else: print(__doc__); sys.exit(2)
