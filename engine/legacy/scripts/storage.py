"""storage.py - keeps FlowIQ Automation's disk use low without slowing the daily work (standard library only).

Runs once a day inside the Windows Tally agent (agent.py -> storage.housekeep), and on demand:
  python scripts/storage.py stats                      size of every company's folders
  python scripts/storage.py archive [--company <id>]   archive now (same as the daily housekeeping)
  python scripts/storage.py list <company_id>          what is in the archives
  python scripts/storage.py restore <company_id> <archive.zip> [<dest folder>]   unpack an archive (read-back)
  python scripts/storage.py changes <company_id>       count change-log rows, recent + archived (read-back check)

What is archived (fast, recent data is never touched):
  raw/<kind>/<period>/<run>/      Tally's raw XML replies  -> raw/_archive/<kind>/<run>.zip       all but the newest run of each kind
  staging/<run>/                  parsed fetch (CSV)       -> staging/_archive/<run>.zip         only runs already committed, all but the newest
  reports/<period>/<file>         MIS files older than 60 days -> reports/_archive/<period>_<YYYY-MM>.zip (files still waiting in the outbox are kept)
  sync/changes_log.csv            rows older than 120 days -> sync/archive/changes_log_<YYYY-MM>.csv.gz (one file per month)
Every zip is written to a temporary name, re-opened and checked (CRC + file count + sizes) and only then is the original removed.
data/ (the working tables), findings, actions, evidence, history and state are never archived.
"""
import csv, datetime as dt, gzip, io, json, os, shutil, sys, zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEEP_REPORT_DAYS = 60
KEEP_CHANGES_DAYS = 120
STATE = os.path.join(ROOT, "logs", "storage_state.json")

def _jread(p, d):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return d

def _jwrite(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f: json.dump(o, f, indent=1)
    os.replace(p + ".tmp", p)

def companies():
    base = os.path.join(ROOT, "companies")
    return sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d))) if os.path.isdir(base) else []

def size_of(p):
    if os.path.isfile(p): return os.path.getsize(p)
    t = 0
    for dp, _, fs in os.walk(p):
        for f in fs:
            try: t += os.path.getsize(os.path.join(dp, f))
            except OSError: pass
    return t

def _zip_dir(src, dst):
    """Zip a folder, verify the zip, then remove the folder. Returns (bytes_before, bytes_after) or None if skipped."""
    files = [os.path.join(dp, f) for dp, _, fs in os.walk(src) for f in fs]
    if not files: shutil.rmtree(src, ignore_errors=True); return (0, 0)
    before = sum(os.path.getsize(f) for f in files)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp"
    if os.path.exists(dst):                       # never overwrite an existing archive: add a suffix
        k = 2
        while os.path.exists(dst[:-4] + f"_{k}.zip"): k += 1
        dst = dst[:-4] + f"_{k}.zip"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in files: z.write(f, os.path.relpath(f, src))
    with zipfile.ZipFile(tmp) as z:               # verify before deleting anything
        if z.testzip() is not None: os.remove(tmp); raise IOError(f"archive check failed for {src}")
        info = {i.filename.replace("\\", "/"): i.file_size for i in z.infolist()}
    for f in files:
        rel = os.path.relpath(f, src).replace("\\", "/")
        if info.get(rel) != os.path.getsize(f): os.remove(tmp); raise IOError(f"archive size mismatch for {rel}")
    os.replace(tmp, dst)
    shutil.rmtree(src)
    return (before, os.path.getsize(dst))

def _raw_runs(cdir_):
    """raw/<kind>/<period>/<run_id>/ folders, newest last per kind."""
    out = {}
    base = os.path.join(cdir_, "raw")
    if not os.path.isdir(base): return out
    for kind in os.listdir(base):
        if kind.startswith("_") or not os.path.isdir(os.path.join(base, kind)): continue
        runs = []
        for period in os.listdir(os.path.join(base, kind)):
            pd_ = os.path.join(base, kind, period)
            if not os.path.isdir(pd_): continue
            for r in os.listdir(pd_):
                if os.path.isdir(os.path.join(pd_, r)): runs.append(os.path.join(pd_, r))
        out[kind] = sorted(runs, key=lambda p: os.path.basename(p))
    return out

def archive_company(cid, log=print, now=None):
    now = now or dt.datetime.now()
    cdir_ = os.path.join(ROOT, "companies", cid); rep = {"company": cid, "archived": [], "saved_bytes": 0, "errors": []}
    if not os.path.isdir(cdir_): return rep
    def did(kind, path, b):
        rep["archived"].append(f"{kind}: {os.path.relpath(path, cdir_)}"); rep["saved_bytes"] += max(0, b[0] - b[1])
    # 1. raw XML: keep the newest run of each kind
    for kind, runs in _raw_runs(cdir_).items():
        for r in runs[:-1]:
            if os.path.exists(os.path.join(r, ".lock")): continue
            try:
                b = _zip_dir(r, os.path.join(cdir_, "raw", "_archive", kind, os.path.basename(r) + ".zip")); did("raw", r, b)
                p = os.path.dirname(r)
                if os.path.isdir(p) and not os.listdir(p): os.rmdir(p)
            except Exception as e: rep["errors"].append(f"raw {os.path.basename(r)}: {e}")
    # 2. staging: only runs already committed (state/processed.json), keep the newest committed run
    done = set(_jread(os.path.join(cdir_, "state", "processed.json"), {"runs": []}).get("runs", []))
    st = os.path.join(cdir_, "staging")
    if os.path.isdir(st):
        runs = sorted(d for d in os.listdir(st) if not d.startswith("_") and os.path.isdir(os.path.join(st, d)) and d in done)
        for r in runs[:-1]:
            try: b = _zip_dir(os.path.join(st, r), os.path.join(st, "_archive", r + ".zip")); did("staging", r, b)
            except Exception as e: rep["errors"].append(f"staging {r}: {e}")
    # 3. old MIS reports (not waiting in the outbox)
    rp = os.path.join(cdir_, "reports")
    if os.path.isdir(rp):
        ob = _jread(os.path.join(rp, "outbox.json"), {"items": []}).get("items", [])
        waiting = {os.path.basename(str(i.get("file") or i.get("path") or i.get("attachment") or "")) for i in ob if not i.get("delivered")}
        cutoff = (now - dt.timedelta(days=KEEP_REPORT_DAYS)).timestamp()
        for period in os.listdir(rp):
            pdir = os.path.join(rp, period)
            if period.startswith("_") or not os.path.isdir(pdir): continue
            old = [f for f in os.listdir(pdir) if os.path.isfile(os.path.join(pdir, f)) and os.path.getmtime(os.path.join(pdir, f)) < cutoff and f not in waiting]
            by_month = {}
            for f in old: by_month.setdefault(dt.datetime.fromtimestamp(os.path.getmtime(os.path.join(pdir, f))).strftime("%Y-%m"), []).append(f)
            for month, fs in by_month.items():
                try:
                    dst = os.path.join(rp, "_archive", f"{period}_{month}.zip"); os.makedirs(os.path.dirname(dst), exist_ok=True)
                    before = sum(os.path.getsize(os.path.join(pdir, f)) for f in fs); z0 = os.path.getsize(dst) if os.path.exists(dst) else 0
                    with zipfile.ZipFile(dst, "a", zipfile.ZIP_DEFLATED) as z:
                        have = set(z.namelist())
                        for f in fs:
                            if f not in have: z.write(os.path.join(pdir, f), f)
                    with zipfile.ZipFile(dst) as z:
                        if z.testzip() is not None or not set(fs) <= set(z.namelist()): raise IOError("report archive check failed")
                    for f in fs: os.remove(os.path.join(pdir, f))
                    rep["archived"].append(f"reports: {len(fs)} file(s) {period} {month}"); rep["saved_bytes"] += max(0, before - (os.path.getsize(dst) - z0))
                except Exception as e: rep["errors"].append(f"reports {period} {month}: {e}")
    # 4. change log: rows older than KEEP_CHANGES_DAYS -> monthly .csv.gz
    cl = os.path.join(cdir_, "sync", "changes_log.csv")
    if os.path.isfile(cl):
        try: _rotate_changes(cl, now, rep)
        except Exception as e: rep["errors"].append(f"changes_log: {e}")
    if rep["archived"]: log(f"storage {cid}: archived {len(rep['archived'])} item(s), saved {rep['saved_bytes']/1e6:.1f} MB")
    for e in rep["errors"]: log(f"storage {cid}: {e}")
    return rep

def _rotate_changes(path, now, rep):
    cutoff = (now - dt.timedelta(days=KEEP_CHANGES_DAYS)).isoformat()
    with open(path, newline="", encoding="utf-8") as f:
        r = csv.reader(f); header = next(r, None); rows = list(r)
    if not header or "detected_at" not in header: return
    i = header.index("detected_at")
    old = [x for x in rows if len(x) > i and x[i] and x[i] < cutoff]
    if not old: return
    keep = [x for x in rows if not (len(x) > i and x[i] and x[i] < cutoff)]
    by_month = {}
    for x in old: by_month.setdefault(x[i][:7], []).append(x)
    adir = os.path.join(os.path.dirname(path), "archive"); os.makedirs(adir, exist_ok=True)
    for month, xs in by_month.items():
        gz = os.path.join(adir, f"changes_log_{month}.csv.gz"); prev = []
        if os.path.exists(gz):
            with gzip.open(gz, "rt", newline="", encoding="utf-8") as g: rr = csv.reader(g); next(rr, None); prev = list(rr)
        seen = {tuple(x) for x in prev}; allrows = prev + [x for x in xs if tuple(x) not in seen]
        with gzip.open(gz + ".tmp", "wt", newline="", encoding="utf-8") as g:
            w = csv.writer(g); w.writerow(header); w.writerows(allrows)
        with gzip.open(gz + ".tmp", "rt", newline="", encoding="utf-8") as g:                 # verify read-back
            if sum(1 for _ in csv.reader(g)) != len(allrows) + 1: raise IOError("gz check failed")
        os.replace(gz + ".tmp", gz)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f: w = csv.writer(f); w.writerow(header); w.writerows(keep)
    os.replace(tmp, path)
    rep["archived"].append(f"changes_log: {len(old)} row(s) older than {KEEP_CHANGES_DAYS} days")

def read_changes(cid, include_archive=True):
    """All change-log rows (archived months first, then the live file) as dicts - the read-back path."""
    d = os.path.join(ROOT, "companies", cid, "sync"); out = []
    if include_archive and os.path.isdir(os.path.join(d, "archive")):
        for f in sorted(os.listdir(os.path.join(d, "archive"))):
            if f.endswith(".csv.gz"):
                with gzip.open(os.path.join(d, "archive", f), "rt", newline="", encoding="utf-8") as g: out += list(csv.DictReader(g))
    if os.path.isfile(os.path.join(d, "changes_log.csv")):
        with open(os.path.join(d, "changes_log.csv"), newline="", encoding="utf-8") as f: out += list(csv.DictReader(f))
    return out

def restore(cid, archive, dest=None):
    """Unpack one archive (path relative to the company folder, or absolute) into dest (default: next to it, without .zip)."""
    cdir_ = os.path.join(ROOT, "companies", cid); p = archive if os.path.isabs(archive) else os.path.join(cdir_, archive)
    dest = dest or p[:-4]
    with zipfile.ZipFile(p) as z: z.extractall(dest)
    return dest

def list_archives(cid):
    cdir_ = os.path.join(ROOT, "companies", cid); out = []
    for dp, _, fs in os.walk(cdir_):
        for f in fs:
            if f.endswith(".zip") or f.endswith(".csv.gz"): out.append((os.path.relpath(os.path.join(dp, f), cdir_), os.path.getsize(os.path.join(dp, f))))
    return sorted(out)

def stats():
    out = {}
    for c in companies():
        cd = os.path.join(ROOT, "companies", c)
        out[c] = {d: size_of(os.path.join(cd, d)) for d in sorted(os.listdir(cd)) if os.path.isdir(os.path.join(cd, d))}
        out[c]["_total"] = sum(out[c].values())
    return out

def housekeep(log=print, force=False):
    """Once a day (called by the Windows agent after its sync check). Never raises."""
    st = _jread(STATE, {}); today = dt.date.today().isoformat()
    if not force and st.get("last_run") == today: return None
    reps = []
    for c in companies():
        if c.startswith("_"): continue
        try: reps.append(archive_company(c, log))
        except Exception as e: log(f"storage {c}: {e}")
    st.update(last_run=today, last_saved_bytes=sum(r["saved_bytes"] for r in reps), last_errors=sum(len(r["errors"]) for r in reps))
    _jwrite(STATE, st)
    return reps

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"): print(__doc__); sys.exit(0)
    if a[0] == "stats":
        for c, d in stats().items(): print(c, " ".join(f"{k}={v/1e6:.1f}MB" for k, v in d.items()))
    elif a[0] == "archive":
        cs = [a[a.index("--company") + 1]] if "--company" in a else [c for c in companies() if not c.startswith("_")]
        for c in cs: print(json.dumps(archive_company(c), indent=1))
    elif a[0] == "list":
        for p, s in list_archives(a[1]): print(f"{s/1e6:8.2f} MB  {p}")
    elif a[0] == "restore":
        print(restore(a[1], a[2], a[3] if len(a) > 3 else None))
    elif a[0] == "changes":
        rows = read_changes(a[1]); print(len(rows), "change-log rows (archived + recent)")
    else: print(__doc__); sys.exit(2)
