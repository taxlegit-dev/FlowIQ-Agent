"""evidence_intake.py - documents from the folders the owner added in the FlowIQ agent (any folder, any name, any layout).

The agent copies each folder into  companies/<c>/evidence/_sources/<id>/  with a manifest (size, modified time, SHA-256 and the
original path of every file). This script works out what each file is, extracts and checks its data, and makes the validated
data available to the use cases - without changing any use case:

  scan   - every file not seen before (by SHA-256) is classified by its structure first (e.g. a GSTR-2B download), by an owner's
           earlier decision, or else queued for FlowIQ's AI review with a sample only: file name, sheet names, headings and the
           first rows, or the first part of the text. Secret columns (passwords, PINs, OTPs ...) are never read or sent.
           -> evidence/intake/pending_ai.json
  apply  - joins the AI's answers (evidence/intake/ai_decisions.json, written by the engine), applies the confidence levels
           (config evidence_types.yaml > intake), maps registers to the columns the use cases read, checks every row, writes
           the validated rows with their source (file, sheet, row), places files where a use case reads a fixed folder, and
           lists what needs the owner's check. Held or unchecked data never reaches a calculation or an action.
           -> evidence/intake/files.json, extracted/<sha>.csv, flagged_rows.csv, review.json, summary.json

Nothing here is specific to a company, a folder name or a file name: the document types, their columns and where they are
used come from config/evidence_types.yaml.
Usage: python scripts/evidence_intake.py scan|apply <company_id>
"""
import datetime as dt, glob, hashlib, json, os, re, shutil, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import ROOT, cdir, evidence_cfg, now, read_csv, write_csv

VERSION = 1
TABULAR = (".csv", ".tsv", ".xlsx", ".xlsm", ".xls")
TEXTUAL = (".txt", ".md", ".html", ".htm", ".eml", ".json", ".xml")
READABLE = TABULAR + TEXTUAL + (".pdf", ".docx")
UNREAD = {".jpg": "an image", ".jpeg": "an image", ".png": "an image", ".doc": "an old Word file (save it as .docx)",
          ".msg": "an Outlook message (save it as .eml or PDF)", ".zip": "an archive (its files are read separately)"}


# ------------------------------------------------------------------ small helpers
def jread(p, d):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return d

def jwrite(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f: json.dump(o, f, ensure_ascii=False, indent=1, default=str)
    os.replace(p + ".tmp", p)

def idir(cid, *p): return cdir(cid, "evidence", "intake", *p)

def norm_head(c): return re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_")

def cfg(cid):
    c = evidence_cfg(cid)
    i = dict({"accept": 0.85, "review": 0.60, "max_ai_files_per_run": 40, "sample_rows": 20, "text_chars": 4000,
              "secret_columns": r"(?i)(password|\bpin\b|\botp\b|cvv|secret|token|credential)"}, **(c.get("intake") or {}))
    return c, i

def secret(col, pattern): return bool(re.search(pattern, str(col).strip()))


# ------------------------------------------------------------------ what the agent copied
def inventory(cid):
    """Every file in the agent's folders: [{sha, sid, label, rel, path (relative to ROOT), original, size}] (ZIP members included)."""
    base = cdir(cid, "evidence", "_sources")
    out = []
    for s in jread(os.path.join(base, "sources.json"), {}).get("sources", []):
        sid = s.get("id")
        if not sid or not os.path.isdir(os.path.join(base, sid)): continue
        man = jread(os.path.join(base, f"{sid}.manifest.json"), {}).get("files", {})
        for rel, m in man.items():
            items = [(rel, m.get("sha256"), m.get("size"), m.get("original", rel))]
            if rel.lower().endswith(".zip"):
                items = [(z["rel"], z["sha256"], z.get("size"), f"{m.get('original', rel)} > {z['rel'].split('.d/', 1)[-1]}") for z in m.get("members", [])]
            for r, sha, size, orig in items:
                p = os.path.join(base, sid, r)
                if not sha or not os.path.isfile(p): continue
                out.append({"sha": sha, "sid": sid, "label": s.get("label", ""), "rel": r, "size": size, "original": orig,
                            "path": os.path.relpath(p, ROOT).replace("\\", "/"),
                            # a file fetched by a connector arrives typed (agent connectors: .flowiq_types.json)
                            "hint_type": m.get("hint_type", "") if r == rel else "", "hint_period": m.get("hint_period", "") if r == rel else "",
                            "connector": s.get("connector", "")})
    return out


# ------------------------------------------------------------------ reading a sample (never the secret columns)
def _header_row(df):
    """Row (0-based) that looks like the headings: the first of the top rows with the most text cells (at least 2)."""
    best, at = 0, 0
    for i in range(min(len(df), 12)):
        row = [str(x).strip() for x in df.iloc[i].tolist() if str(x).strip() not in ("", "nan", "None")]
        txt = [x for x in row if not re.fullmatch(r"[-+]?[\d,.]+%?", x)]
        if len(txt) >= 2 and len(txt) > best: best, at = len(txt), i
    return at

def read_tables(p, max_rows=None):
    """[(sheet, header_row, DataFrame with the file's own headings)] - every sheet, values as text."""
    ext = os.path.splitext(p)[1].lower()
    raw = []
    try:
        if ext in (".csv", ".tsv"):
            raw = [("", pd.read_csv(p, sep="\t" if ext == ".tsv" else None, engine="python", header=None, dtype=str, nrows=max_rows,
                                    encoding="utf-8-sig", on_bad_lines="skip"))]
        else:
            raw = list(pd.read_excel(p, sheet_name=None, header=None, dtype=str, nrows=max_rows).items())
    except Exception:
        return []
    out = []
    for sh, df in raw:
        df = df.dropna(how="all").dropna(axis=1, how="all").fillna("")
        if df.empty: continue
        h = _header_row(df)
        head = [str(x).strip() or f"column_{j + 1}" for j, x in enumerate(df.iloc[h].tolist())]
        seen = {}
        for j, x in enumerate(head):                       # duplicate headings get a suffix so no column is lost
            if x in seen: seen[x] += 1; head[j] = f"{x}_{seen[x]}"
            else: seen[x] = 0
        body = df.iloc[h + 1:].copy(); body.columns = head
        out.append((str(sh), int(h), body.reset_index(drop=True)))
    return out

def read_text(p, limit):
    ext = os.path.splitext(p)[1].lower()
    try:
        if ext in TEXTUAL:
            with open(p, encoding="utf-8", errors="ignore") as f: t = f.read(limit * 3)
            if ext in (".html", ".htm", ".xml"): t = re.sub(r"<[^>]+>", " ", t)
            return re.sub(r"\s+", " ", t)[:limit]
        if ext == ".pdf":
            import pdfplumber
            with pdfplumber.open(p) as pdf: t = " ".join((pg.extract_text() or "") for pg in pdf.pages[:3])
            return re.sub(r"\s+", " ", t)[:limit]
        if ext == ".docx":
            import docx; return re.sub(r"\s+", " ", " ".join(par.text for par in docx.Document(p).paragraphs))[:limit]
    except Exception:
        return ""
    return ""

REDACT = re.compile(r"(?i)\b(password|passcode|pwd|pin|otp|cvv|secret|api[ _-]?key|token)\b\s*[:=]\s*\S+")

def sample(it, icfg):
    """What FlowIQ's AI review sees for one file: name, folder, sheets with headings and the first rows, or the start of the text."""
    p = os.path.join(ROOT, it["path"]); ext = os.path.splitext(p)[1].lower()
    s = {"sha": it["sha"], "file_name": os.path.basename(it["rel"]), "folder": f"{it['label']}/{os.path.dirname(it['rel'])}".rstrip("/"),
         "ext": ext, "size": it.get("size"), "sheets": [], "text": ""}
    if ext in TABULAR:
        for sh, h, df in read_tables(p, max_rows=int(icfg["sample_rows"]) + 15)[:6]:
            cols = [c for c in df.columns if not secret(c, icfg["secret_columns"])]
            s["sheets"].append({"name": sh, "header_row": h, "headers": cols,
                                "rows": df[cols].head(int(icfg["sample_rows"])).astype(str).values.tolist()})
    else:
        s["text"] = REDACT.sub(r"\1: [removed]", read_text(p, int(icfg["text_chars"])))
    return s


# ------------------------------------------------------------------ recognised by structure (no AI needed)
def _period_mmyyyy(v):
    m = re.fullmatch(r"(\d{2})(\d{4})", str(v or "").strip())
    return f"{m.group(2)}-{m.group(1)}" if m and 1 <= int(m.group(1)) <= 12 else ""

def structural(p):
    """-> (type, confidence, period, reason) for documents whose structure identifies them beyond doubt, else None."""
    ext = os.path.splitext(p)[1].lower()
    if ext == ".json":
        try:
            raw = json.load(open(p, encoding="utf-8"))
        except Exception:
            return None
        d = raw.get("data", raw) if isinstance(raw, dict) else {}
        if isinstance(d, dict) and isinstance(d.get("docdata"), dict) and any(k in d["docdata"] for k in ("b2b", "cdnr", "b2ba", "cdnra")):
            per = _period_mmyyyy(d.get("rtnprd")) or _period_mmyyyy(raw.get("rtnprd"))
            return "gstr2b", 0.99, per, "GST portal GSTR-2B download (JSON: return period and B2B / credit-note sections)"
    if ext in (".xlsx", ".xls"):
        try:
            names = [n.upper().replace(" ", "") for n in pd.ExcelFile(p).sheet_names]
        except Exception:
            return None
        if any(n.startswith("B2B") for n in names) and any(n in ("README", "READ_ME", "README.", "ITCAVAILABLE", "ITCAVAILABLE") or n.startswith("ITC") for n in names):
            per = ""
            try:
                rd = pd.read_excel(p, sheet_name=0, header=None, dtype=str).fillna("").astype(str)
                txt = " ".join(rd.head(20).values.ravel())
                m = re.search(r"(?i)tax\s*period\D{0,20}(january|february|march|april|may|june|july|august|september|october|november|december)\D{0,6}(\d{4})?", txt)
                y = re.search(r"(?i)financial\s*year\D{0,10}(\d{4})\s*-\s*(\d{2,4})", txt)
                if m:
                    mo = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"].index(m.group(1).lower()) + 1
                    yr = int(m.group(2)) if m.group(2) else (int(y.group(1)) + (1 if mo <= 3 else 0) if y else 0)
                    per = f"{yr:04d}-{mo:02d}" if yr else ""
            except Exception:
                pass
            return "gstr2b", 0.95, per, "GST portal GSTR-2B download (Excel: B2B and ITC sheets)"
    return None


# ------------------------------------------------------------------ scan
def scan(cid):
    C, I = cfg(cid)
    state = jread(idir(cid, "files.json"), {"version": VERSION, "files": {}})
    files = state.get("files", {})
    over = jread(idir(cid, "overrides.json"), {})
    inv = inventory(cid)
    pending, queued = [], 0
    for it in inv:
        rec = files.get(it["sha"])
        o = over.get(it["sha"])
        if rec and rec.get("version") == VERSION and rec.get("status") not in ("pending", "ai_failed") and not (o and o.get("at", "") > rec.get("decided_at", "")):
            continue                                       # seen before, nothing new decided: never processed twice
        p = os.path.join(ROOT, it["path"]); ext = os.path.splitext(p)[1].lower()
        prev = rec or {}
        rec = {"version": VERSION, "sha": it["sha"], "name": os.path.basename(it["rel"]), "ext": ext, "status": "pending",
               "first_seen": prev.get("first_seen", now()), "locations": prev.get("locations", [])}
        if prev.get("ai"): rec["ai"] = prev["ai"]           # the AI's column mapping is kept for an owner's confirmation
        if o:
            rec.update(type=o.get("type", ""), confidence=1.0, method="owner", period=o.get("period", ""), reasons=f"Confirmed by {o.get('by', 'the owner')}")
            if o.get("type") == "ignore": rec.update(type="", status="ignored")
        elif it.get("hint_type") in C["types"]:          # fetched from a connected account: what it is, is known
            rec.update(type=it["hint_type"], confidence=1.0, method="connector", period=it.get("hint_period", ""),
                       reasons=f"Fetched from {it.get('label') or 'a connected account'} (connected account)")
        elif ext in UNREAD or ext not in READABLE:
            rec.update(status="unsupported", reasons=f"Not read: {UNREAD.get(ext, 'this file type is not read')}")
        else:
            st = structural(p)
            if st:
                rec.update(type=st[0], confidence=st[1], method="structure", period=st[2], reasons=st[3])
            elif ext == ".pdf" and not read_text(p, 200).strip():
                rec.update(status="unsupported", reasons="Scanned PDF or image without text - reading scanned documents is switched off")
            elif queued < int(I["max_ai_files_per_run"]):
                s = sample(it, I)
                if not s["sheets"] and not s["text"].strip():
                    rec.update(status="unsupported", reasons="The file is empty or could not be opened")
                else:
                    pending.append(s); queued += 1
            else:
                rec.update(reasons="Waiting: more files than one run reads - continues in the next run")
        files[it["sha"]] = rec
    cat = {k: {"name": v.get("name", k), "proves": v.get("proves", ""), "used_by": v.get("used_by", []),
               "fields": [{kk: f.get(kk) for kk in ("name", "desc", "required")} for f in (C.get("fields", {}).get(k) or [])]}
           for k, v in C["types"].items()}
    state["files"] = files
    jwrite(idir(cid, "files.json"), state)
    jwrite(idir(cid, "pending_ai.json"), {"catalogue": cat, "files": pending})
    print(cid, len(inv), "files in the agent's folders;", len(pending), "for FlowIQ's AI review")
    return pending


# ------------------------------------------------------------------ checking rows
EMAIL = re.compile(r"^[\w.+'-]+@[\w-]+(\.[\w-]+)+$")

def _num(v):
    t = re.sub(r"[,\s₹]|rs\.?|inr", "", str(v).strip().lower())
    t = t[1:-1] if t.startswith("(") and t.endswith(")") else t
    try: float(t); return True
    except ValueError: return False

def _date(v):
    try: return not pd.isna(pd.to_datetime(str(v), dayfirst=True, errors="coerce"))
    except Exception: return False

def _month(v):
    s = str(v).strip()
    return bool(re.fullmatch(r"\d{4}-\d{2}|\d{2}[-/]\d{4}|[A-Za-z]{3,9}[-\s']?\d{2,4}|(19|20)\d{2}(0[1-9]|1[0-2])", s)) or _date(s)

def check_value(kind, v, ctx):
    """-> (ok, value to store, problem)"""
    s = str(v).strip()
    if s in ("", "nan", "None"): return True, "", ""
    if kind == "number": return (True, s, "") if _num(s) else (False, s, "not a number")
    if kind == "date": return (True, s, "") if _date(s) else (False, s, "not a date")
    if kind == "month": return (True, s, "") if _month(s) else (False, s, "not a month")
    if kind == "email":
        parts = [x.strip() for x in re.split(r"[;,\s]+", s) if x.strip()]
        bad = [x for x in parts if not EMAIL.match(x)]
        return (not bad, ", ".join(parts), "email address not valid" if bad else "")
    if kind == "mobile":
        d = re.sub(r"\D", "", s)
        return (True, s, "") if 10 <= len(d) <= 13 else (False, s, "mobile number not valid")
    if kind == "party":
        from evidence_index import _match_party
        m = _match_party(s, ctx["exact"], ctx["keys"])
        return (True, m, "") if m else (False, s, "not a customer or supplier in Tally")
    return True, s, ""

def _party_ctx(cid):
    from evidence_index import party_keys, norm
    from detect_changes import ledger_primary
    led = read_csv(cdir(cid, "data", "masters", "ledgers.csv"))
    lp = ledger_primary(led, read_csv(cdir(cid, "data", "masters", "groups.csv")), cid) if not led.empty else {}
    parties = [n for n in led.get("NAME", []) if lp.get(n) in ("Sundry Debtors", "Sundry Creditors")]
    return {"exact": {norm(p): p for p in parties}, "keys": {k: n for n, (_f, k) in party_keys(parties).items() if k}}

def _auto_map(headers, fields):
    """Headings that already name a field (the same matching the use cases use: equal, or starting with the field name)."""
    out = {}
    nh = {h: norm_head(h) for h in headers}
    for f in fields:
        n = norm_head(f["name"])
        for h, hn in nh.items():
            if h in out.values(): continue
            if hn == n or hn.startswith(n + "_") or hn == n.replace("_", ""):
                out[f["name"]] = h; break
    return out

def extract(cid, it, rec, fields, ai, icfg, ctx):
    """Map the register's columns, check every row, write the validated rows with their source. -> (status, reason, flagged)"""
    p = os.path.join(ROOT, it["path"])
    tables = read_tables(p)
    if not tables: return "review", "The file could not be read as a table", []
    want = (ai or {}).get("sheet") or ""
    tables = sorted(tables, key=lambda t: (t[0] != want, -len(t[2])))
    sh, hrow, df = tables[0]
    keep = [c for c in df.columns if not secret(c, icfg["secret_columns"])]
    df = df[keep]
    amap = _auto_map(df.columns, fields)
    for m in (ai or {}).get("mapping") or []:
        if m.get("field") in {f["name"] for f in fields} and m.get("header") in df.columns and float(m.get("confidence") or 0) >= icfg["review"]:
            amap.setdefault(m["field"], m["header"])
    req = [f["name"] for f in fields if f.get("required")]
    missing = [f for f in req if f not in amap]
    if missing: return "review", "Needed column(s) not found: " + ", ".join(missing), []
    if it.get("type") == "contacts" and not ({"email", "mobile"} & set(amap)):
        return "review", "No email or mobile column found", []
    kinds = {f["name"]: f.get("check", "text") for f in fields}
    rows, flagged = [], []
    for i, r in df.iterrows():
        vals = {f: r[h] for f, h in amap.items()}
        if not any(str(v).strip() for v in vals.values()): continue
        out, probs = {}, []
        for f, v in vals.items():
            ok, val, why = check_value(kinds.get(f, "text"), v, ctx)
            out[f] = val
            if not ok: probs.append(f"{f}: {why} ({str(v)[:40]})")
            if f == "party" and ok and str(v).strip() and val != str(v).strip(): out["x_party_as_written"] = str(v).strip()
        for f in req:
            if not str(out.get(f, "")).strip(): probs.append(f"{f}: empty")
        if it.get("type") == "contacts" and not (out.get("email") or out.get("mobile")): probs.append("no email or mobile")
        src_row = int(i) + hrow + 2                       # row number as the owner sees it in the file
        if probs:
            flagged.append({"sha": it["sha"], "file": it["original"], "sheet": sh, "row": src_row, "problem": "; ".join(probs)[:300]})
            continue
        for c in df.columns:
            if c not in amap.values(): out["x_" + norm_head(c)] = r[c]
        out.update(fiq_source_file=it["original"], fiq_sheet=sh, fiq_source_row=src_row, fiq_sha256=it["sha"])
        rows.append(out)
    if not rows: return "review", f"No row passed the checks ({len(flagged)} row(s) with problems)", flagged
    cols = [f["name"] for f in fields if f["name"] in amap] + sorted({k for r in rows for k in r if k.startswith("x_")}) + ["fiq_source_file", "fiq_sheet", "fiq_source_row", "fiq_sha256"]
    out_p = idir(cid, "extracted", f"{it['sha'][:16]}.csv")
    write_csv(pd.DataFrame(rows).reindex(columns=cols), out_p)
    rec.update(extracted=os.path.relpath(out_p, ROOT).replace("\\", "/"), mapping={f: h for f, h in amap.items()}, sheet=sh,
               rows_ok=len(rows), rows_flagged=len(flagged))
    return "accepted", "", flagged


# ------------------------------------------------------------------ placing files for use cases that read a fixed folder
def _hashes(folder):
    out = set()
    for p in glob.glob(os.path.join(folder, "**", "*"), recursive=True):
        if os.path.isfile(p):
            try:
                h = hashlib.sha256()
                with open(p, "rb") as f:
                    for ch in iter(lambda: f.read(1 << 20), b""): h.update(ch)
                out.add(h.hexdigest())
            except OSError:
                pass
    return out

def place(cid, it, rec, template):
    """Copy a validated file into the folder its use case reads (e.g. gstr2b/<YYYY-MM>/). The same content already there is
    never added twice; a different file with the same name is never overwritten."""
    if "{period}" in template and not rec.get("period"):
        return "review", "The tax period could not be read from the file"
    rel = template.format(period=rec.get("period", ""), source=re.sub(r"[^A-Za-z0-9._-]+", "_", it["label"] or it["sid"]))
    target_dir = cdir(cid, "evidence", *rel.split("/"))
    top = cdir(cid, "evidence", rel.split("/")[0])
    if it["sha"] in _hashes(top):
        rec["placed"] = rel; return "accepted", ""
    name = os.path.basename(it["rel"])
    t = os.path.join(target_dir, name)
    if os.path.exists(t):
        t = os.path.join(target_dir, f"{it['sha'][:8]}_{name}")
    os.makedirs(target_dir, exist_ok=True)
    shutil.copy2(os.path.join(ROOT, it["path"]), t)
    rec["placed"] = os.path.relpath(t, ROOT).replace("\\", "/")
    return "accepted", ""


# ------------------------------------------------------------------ apply
def apply(cid):
    C, I = cfg(cid)
    T, F, PL = C["types"], C.get("fields") or {}, C.get("placement") or {}
    old = jread(idir(cid, "files.json"), {"files": {}})
    files = old.get("files", {})
    before = {k: (v.get("status"), v.get("type")) for k, v in files.items()}
    ai = jread(idir(cid, "ai_decisions.json"), {})
    inv = inventory(cid)
    ctx = _party_ctx(cid)
    flagged_all = [r for r in read_csv(idir(cid, "flagged_rows.csv")).to_dict("records")] if os.path.exists(idir(cid, "flagged_rows.csv")) else []
    present = {it["sha"] for it in inv}
    redo = set()
    for it in inv:
        rec = files.get(it["sha"]) or {"version": VERSION, "sha": it["sha"], "name": os.path.basename(it["rel"]), "status": "pending"}
        rec.setdefault("locations", [])
        loc = {"source_id": it["sid"], "source": it["label"], "rel": it["rel"], "original": it["original"], "copy": it["path"]}
        if loc not in rec["locations"]: rec["locations"] = [x for x in rec["locations"] if x.get("copy") != it["path"]] + [loc]
        d = ai.get(it["sha"])
        if rec.get("status") == "pending" and not rec.get("method") and d:
            if d.get("error"):
                rec.update(status="ai_failed", reasons="FlowIQ's AI review could not be completed - it is tried again in the next run")
            else:
                t = d.get("type") if d.get("type") in T else ""
                rec.update(type=t, confidence=float(d.get("confidence") or 0) if t else 0.0, method="ai", period=d.get("period") or "",
                           parties=d.get("parties") or [], reasons=(d.get("reasons") or "")[:600], ai=d)
                if not t: rec["reasons"] = "Not recognised as a document FlowIQ uses. " + rec["reasons"]
        if rec.get("status") != "pending" or not rec.get("method"):
            files[it["sha"]] = rec; continue             # decided before (never processed twice), or still waiting for the AI review
        conf, t = float(rec.get("confidence") or 0), rec.get("type") or ""
        it = dict(it, type=t)
        rec.pop("extracted", None); rec.pop("placed", None)
        flagged_all = [r for r in flagged_all if r.get("sha") != it["sha"]]
        if not t:
            rec["status"] = "held"
        elif conf >= I["accept"] or rec.get("method") == "owner":
            status, why = "accepted", ""
            if t in F:
                status, why, fl = extract(cid, it, rec, F[t], rec.get("ai"), I, ctx)
                flagged_all += fl
            if status == "accepted" and t in PL:
                status, why = place(cid, it, rec, PL[t])
            rec["status"] = status
            if why: rec["reasons"] = (why + ". " + (rec.get("reasons") or ""))[:600]
        elif conf >= I["review"]:
            rec["status"] = "review"
            rec["reasons"] = f"FlowIQ is {round(conf * 100)}% sure this is {T[t]['name']} - confirm it before it is used. " + (rec.get("reasons") or "")
        else:
            rec["status"] = "held"
            rec["reasons"] = f"Only {round(conf * 100)}% sure ({T[t]['name']}) - held. " + (rec.get("reasons") or "")
        rec["decided_at"] = now()
        files[it["sha"]] = rec
        redo.add(it["sha"])
    gone = [k for k in files if k not in present]
    for k in gone: files.pop(k)                        # removed from every folder: no longer used
    flagged_all = [r for r in flagged_all if r.get("sha") in present]
    for p in glob.glob(idir(cid, "extracted", "*.csv")):
        if not any(os.path.basename(p).startswith(k[:16]) for k in present): os.remove(p)
    after = {k: (v.get("status"), v.get("type")) for k, v in files.items()}
    changed_types = set()
    for k in set(before) | set(after):
        b, a = before.get(k, (None, None)), after.get(k, (None, None))
        if b != a:
            changed_types |= {t for st, t in (b, a) if st == "accepted" and t}
    changed_types = sorted(changed_types)
    affected = sorted({u for t in changed_types for u in (T.get(t, {}).get("used_by") or [])}, key=lambda u: int(re.sub(r"\D", "", u) or 0))
    write_csv(pd.DataFrame(flagged_all, columns=["sha", "file", "sheet", "row", "problem"]), idir(cid, "flagged_rows.csv"))
    jwrite(idir(cid, "files.json"), {"version": VERSION, "updated_at": now(), "files": files})
    review = []
    for k, v in files.items():
        if v.get("status") in ("review", "held", "unsupported", "ai_failed") or v.get("rows_flagged"):
            loc = (v.get("locations") or [{}])[0]
            review.append({"sha": k, "file": v.get("name"), "original": loc.get("original", ""), "source": loc.get("source", ""),
                           "status": v.get("status"), "type": v.get("type", ""), "type_name": T.get(v.get("type", ""), {}).get("name", ""),
                           "confidence": v.get("confidence", 0), "period": v.get("period", ""), "reasons": v.get("reasons", ""),
                           "rows_flagged": v.get("rows_flagged", 0), "used_by": T.get(v.get("type", ""), {}).get("used_by", [])})
    order = {"review": 0, "accepted": 1, "held": 2, "ai_failed": 3, "unsupported": 4}
    review.sort(key=lambda r: (order.get(r["status"], 9), -float(r["confidence"] or 0)))
    jwrite(idir(cid, "review.json"), {"updated_at": now(), "items": review[:500], "flagged_rows": flagged_all[:500],
                                      "types": {k: v.get("name", k) for k, v in T.items()}})
    per = {}
    for v in files.values():
        for loc in v.get("locations", []):
            s = per.setdefault(loc["source_id"], {"accepted": 0, "review": 0, "held": 0, "unsupported": 0, "pending": 0, "ignored": 0, "files": 0})
            s["files"] += 1
            st = v.get("status", "pending"); st = "held" if st == "ai_failed" else st
            s[st if st in s else "pending"] += 1
    for s in per.values(): s["processed_at"] = now()
    counts = {k: sum(1 for v in files.values() if v.get("status") == k) for k in ("accepted", "review", "held", "unsupported", "pending", "ignored", "ai_failed")}
    summ = {"processed_at": now(), "files": len(files), **counts, "new_or_changed": len(redo), "changed_types": changed_types,
            "affected_use_cases": affected, "sources": per}
    jwrite(idir(cid, "summary.json"), summ)
    try:
        import evidence_index; evidence_index.build(cid)
    except Exception as e: print("evidence index skipped:", e)
    print(cid, json.dumps({k: summ[k] for k in ("files", "accepted", "review", "held", "unsupported", "changed_types", "affected_use_cases")}))
    return summ


if __name__ == "__main__":
    cmd, cid = sys.argv[1], sys.argv[2]
    {"scan": scan, "apply": apply}[cmd](cid)
