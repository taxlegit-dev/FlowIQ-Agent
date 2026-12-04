"""evidence_index.py - builds companies/<c>/evidence/evidence_index.csv from every enabled evidence source.

Sources (Settings > Evidence and data sources):
  local_folder  - a folder on this PC (read directly)
  gmail         - Gmail search; the scheduled Claude run saves matching emails (+attachments) to evidence/_inbox/<source>/
  google_drive  - a Drive folder; the scheduled Claude run downloads its files to evidence/_inbox/<source>/
  google_sheet  - a register (contacts, approvals, vendor terms...); the Claude run exports it as CSV to evidence/_inbox/<source>/
Each file is classified into an evidence type (the source's types, or keywords when a source holds several types),
matched to a Tally party (name in file name / email / text) and to bill or voucher numbers it mentions.
Usage: python scripts/evidence_index.py [company_id]
"""
import os, re, sys, glob
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import ROOT, cdir, read_csv, write_csv, load_yaml, company_ids, now, safe_name, evidence_cfg

TEXT_EXT = (".txt", ".eml", ".csv", ".md", ".json", ".html")

def norm(s): return re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()

def file_text(p, limit=20000):
    ext = os.path.splitext(p)[1].lower()
    try:
        if ext in TEXT_EXT: return open(p, encoding="utf-8", errors="ignore").read(limit)
        if ext == ".pdf":
            import pdfplumber
            with pdfplumber.open(p) as pdf: return " ".join((pg.extract_text() or "") for pg in pdf.pages[:3])[:limit]
        if ext == ".docx":
            import docx; return " ".join(par.text for par in docx.Document(p).paragraphs)[:limit]
    except Exception: return ""
    return ""

STOP = {"ltd", "limited", "pvt", "private", "llp", "inc", "llc", "co", "the", "and", "m", "s", "ms", "of", "india"}
def party_keys(parties):
    """(full normalised name, distinctive 2-word key or '') per party. The short key is used only when it is unique
    and has a real word in it, so 'A.B. Traders' is not matched by any text containing 'a n'."""
    full = {n: norm(n) for n in parties}
    short = {}
    for n, f in full.items():
        w = [x for x in f.split() if x not in STOP]
        k = " ".join(w[:2]) if len(w) >= 2 else (w[0] if w else "")
        if len(k) >= 6 and any(len(x) >= 4 for x in k.split()): short.setdefault(k, []).append(n)
    sk = {}
    for k, ns in short.items():
        if len(ns) == 1: sk[ns[0]] = k
    return {n: (f, sk.get(n, "")) for n, f in full.items() if len(f) >= 4}

def find_party(hay, pkeys):
    """Longest full party name found in the text wins; else a unique distinctive 2-word key (whole words only)."""
    h = " " + hay + " "
    best = ""
    for n, (f, _k) in pkeys.items():
        if " " + f + " " in h and len(f) > len(norm(best)): best = n
    if best: return best
    for n, (_f, k) in pkeys.items():
        if k and " " + k + " " in h: return n
    return ""

def sources_for(cid):
    """Enabled sources with the folder each one is read from (see sources.py: local folders read directly or via the agent's copy,
    Gmail / Drive / Sheet sources from evidence/_inbox/<source>/ where the Claude run saves them)."""
    import sources as SRC
    out = []
    for s in SRC.company_sources(cid):
        if s.get("enabled") is False: continue
        if s["kind"] == "local_folder": path, _how = SRC.resolve_local(cid, s.get("path"), s["name"])
        else: path = SRC.inbox_dir(cid, s)
        out.append({"name": s["name"], "kind": s["kind"], "path": path or "", "types": s["types"], "label": "Real",   # every source is real data
                    "intake": bool(s.get("intake")), "source_id": s.get("source_id", "")})
    return out

def build(cid):
    cat = evidence_cfg(cid)["types"]
    led = read_csv(cdir(cid, "data", "masters", "ledgers.csv"))
    from detect_changes import ledger_primary
    lp = ledger_primary(led, read_csv(cdir(cid, "data", "masters", "groups.csv")), cid) if not led.empty else {}
    parties = [n for n in led.get("NAME", []) if lp.get(n) in ("Sundry Debtors", "Sundry Creditors")]
    pkeys = party_keys(parties)
    refs = set()
    for p in glob.glob(os.path.join(cdir(cid, "data", "transactions"), "*", "*", "vouchers.csv")):
        v = read_csv(p, usecols=["VOUCHERNUMBER", "REFERENCE"]); refs |= {x for x in pd.concat([v["VOUCHERNUMBER"], v["REFERENCE"]]) if len(str(x)) >= 4}
    rows = []
    intake = (__import__("json").load(open(cdir(cid, "evidence", "intake", "files.json"), encoding="utf-8")).get("files", {})
              if os.path.exists(cdir(cid, "evidence", "intake", "files.json")) else {})
    by_copy = {loc.get("copy"): (sha, v) for sha, v in intake.items() for loc in v.get("locations", [])}
    for s in sources_for(cid):
        if s.get("intake"):                        # a folder from the agent: type and status as evidence_intake.py decided them
            for p in glob.glob(os.path.join(s["path"], "**", "*"), recursive=True):
                if not os.path.isfile(p) or p.lower().endswith(".zip"): continue
                rel = os.path.relpath(p, ROOT).replace("\\", "/")
                sha, v = by_copy.get(rel, ("", {}))
                st = v.get("status") or "pending"
                ok = st == "accepted"
                txt = file_text(p) if ok else ""
                hay = norm(os.path.basename(p) + " " + txt[:5000])
                party = (v.get("parties") or [""])[0] if v.get("parties") else ""
                party = find_party(norm(party), pkeys) if party else ""
                party = party or (find_party(hay, pkeys) if ok else "")
                found = [r for r in refs if r in os.path.basename(p) or (txt and r in txt)][:10] if ok else []
                loc = next((x for x in v.get("locations", []) if x.get("copy") == rel), {})
                rows.append({"source": s["name"], "kind": s["kind"], "label": s["label"], "type": v.get("type", "") if ok else (v.get("type", "") or "unclassified"),
                             "file": rel, "party": party, "refs": "|".join(found), "status": "ok" if ok else st,
                             "source_id": s.get("source_id", ""), "original": loc.get("original", ""), "sha256": sha,
                             "confidence": v.get("confidence", ""), "method": v.get("method", ""), "extracted": v.get("extracted", ""),
                             "period": v.get("period", "")})
            continue
        if not os.path.isdir(s["path"]): rows.append({"source": s["name"], "kind": s["kind"], "label": s["label"], "type": ",".join(s["types"]), "file": "", "party": "", "refs": "", "status": "folder not found: " + s["path"]}); continue
        for p in glob.glob(os.path.join(s["path"], "**", "*"), recursive=True):
            bn = os.path.basename(p)
            if not os.path.isfile(p) or bn.startswith(("README", "evidence_index", "gmail_contact", "_")): continue
            fn = os.path.basename(p); txt = file_text(p); hay = norm(fn + " " + txt[:5000])
            t = s["types"][0] if len(s["types"]) == 1 else ""
            sub_ = os.path.relpath(p, s["path"]).replace("\\", "/").split("/")[0]
            if not t and sub_ in cat: t = sub_          # a sub-folder named after an evidence type (e.g. sales_invoices/)
            party = find_party(hay, pkeys)
            if not t and s["kind"] == "gmail" and not s["types"]:   # an email is correspondence with the party it mentions
                t = "vendor_emails" if lp.get(party) == "Sundry Creditors" and "vendor_emails" in cat else "customer_emails"
            if not t:
                cand = [k for k, v in cat.items() if (not s["types"] or k in s["types"]) and any(re.search(r"\b" + re.escape(kw) + r"\b", hay) for kw in v.get("keywords", []))]
                t = cand[0] if cand else ((s["types"] or ["unclassified"])[0] if s["kind"] != "gmail" else "customer_emails")
            found = [r for r in refs if r in fn or (txt and r in txt)][:10]
            rows.append({"source": s["name"], "kind": s["kind"], "label": s["label"], "type": t, "file": os.path.relpath(p, ROOT).replace("\\", "/"),
                         "party": party, "refs": "|".join(found), "status": "ok"})
    df = pd.DataFrame(rows, columns=["source", "kind", "label", "type", "file", "party", "refs", "status",
                                     "source_id", "original", "sha256", "confidence", "method", "extracted", "period"]).fillna("")
    write_csv(df, cdir(cid, "evidence", "evidence_index.csv"))
    try: contact_data(cid, df, parties)
    except Exception as e: print("contact extraction skipped:", e)
    try:
        import sources as SRC; SRC.status(cid)
    except Exception as e: print("source status skipped:", e)
    return df

# ------------------------------------------------------------------ contacts found in the data sources
PARTY_COLS = ("party", "party name", "party_name", "ledger", "ledger name", "customer", "customer name", "client", "client name", "name", "vendor", "member", "company")
EMAIL_COLS = ("email", "e-mail", "email id", "email address", "e mail", "mail", "email_id")
MOBILE_COLS = ("mobile", "mobile no", "mobile number", "phone", "phone no", "phone number", "contact no", "contact number", "whatsapp", "cell")
PERSON_COLS = ("contact person", "contact_person", "person", "contact name", "attention", "poc")
PUBLIC_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "yahoo.co.in", "icloud.com", "rediffmail.com", "zoho.com", "proton.me"}
def own_mail(cid=None):
    """The owner's own mailboxes - the connected mailbox, internal role emails, the owner's inbox (global and per company) - so their
    messages are never suggested as a customer's contact. Taken from this install's settings, never hard-coded. Returns (domains, addresses):
    a company domain covers every address on it; on a public domain (gmail.com, ...) only the exact address is skipped."""
    import json
    txt = []
    for p in (os.path.join(ROOT, "config", "user_settings.json"), os.path.join(ROOT, "config", "companies", cid or "_", "settings.json")):
        try: d = json.load(open(p, encoding="utf-8")); txt.append(json.dumps({k: d.get(k) for k in ("email", "roles")}))
        except Exception: pass
    try: txt.append(json.dumps(load_yaml("settings.yaml").get("emails") or {}))
    except Exception: pass
    addrs = {m.lower() for m in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", " ".join(txt))}
    doms = {a.split("@")[1] for a in addrs if a.split("@")[1] not in PUBLIC_MAIL} | {"example.com", "example.org"}
    return doms, addrs
def is_own(email, own):
    e = email.lower(); d = e.split("@")[-1]
    return e in own[1] or any(d == x or d.endswith("." + x) for x in own[0])

def _col(cols, names):
    low = {norm(c): c for c in cols}
    for n in names:
        if norm(n) in low: return low[norm(n)]
    return None

def _match_party(name, exact, keys):
    n = norm(name)
    if not n: return ""
    if n in exact: return exact[n]
    w = [x for x in n.split() if x not in STOP]
    k = " ".join(w[:2]) if len(w) >= 2 else (w[0] if w else "")
    return keys.get(k, "")

def md_tables(text):
    """Pipe tables in text (| a | b |) -> DataFrames; the header is the first row that names a party column."""
    out, rows = [], []
    def flush():
        if not rows: return
        for i, r in enumerate(rows):
            if _col(r, PARTY_COLS) and (_col(r, EMAIL_COLS) or _col(r, MOBILE_COLS)):
                body = [x + [""] * (len(r) - len(x)) for x in rows[i + 1:]]
                out.append(pd.DataFrame([x[:len(r)] for x in body], columns=[c if c else f"col{j}" for j, c in enumerate(r)])); break
        rows.clear()
    for line in text.splitlines():
        t = line.strip()
        if t.startswith("|") and t.endswith("|"):
            cells = [c.strip().replace("\\_", "_") for c in t.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) or not c for c in cells) and any(cells): continue
            rows.append(cells)
        else: flush()
    flush()
    return out

def contact_data(cid, idx, parties):
    """From the indexed source files: (1) contact registers - CSV/Excel with a party column and email/mobile columns
    -> evidence/contact_registers.csv (Confirmed, source = the data source); (2) Gmail - sender addresses of saved emails that
    mention a party -> evidence/gmail_contact_suggestions.csv (Suggested)."""
    own = own_mail(cid)
    exact = {norm(p): p for p in parties}
    keys = {k: n for n, (_f, k) in party_keys(parties).items() if k}
    regs, sugg = [], []
    ok = idx[idx["status"] == "ok"] if not idx.empty else idx
    for r in ok.to_dict("records") if len(ok) else []:
        if r.get("source_id"):                     # an agent folder: only the rows that passed the checks are used
            if not r.get("extracted"): continue
            r = dict(r, file=r["extracted"])
        p = os.path.join(ROOT, r["file"]); bn = os.path.basename(p).lower()
        if bn.endswith((".csv", ".xlsx", ".xls", ".md", ".txt")):
            try:
                if bn.endswith(".csv"): tabs = [pd.read_csv(p, dtype=str)]
                elif bn.endswith((".xlsx", ".xls")): tabs = list(pd.read_excel(p, sheet_name=None, dtype=str).values())
                else: tabs = md_tables(open(p, encoding="utf-8", errors="ignore").read())   # Google Sheets read through Drive come as text tables
            except Exception: continue
            for t in tabs:
                t = t.fillna(""); pc = _col(t.columns, PARTY_COLS); ec = _col(t.columns, EMAIL_COLS); mc = _col(t.columns, MOBILE_COLS)
                if not pc or not (ec or mc): continue
                prc = _col(t.columns, PERSON_COLS)
                for x in t.to_dict("records"):
                    party = _match_party(x.get(pc, ""), exact, keys)
                    em = str(x.get(ec, "") if ec else "").strip(); mo = str(x.get(mc, "") if mc else "").strip()
                    if party and (("@" in em) or len(re.sub(r"\D", "", mo)) >= 8):
                        regs.append({"party": party, "email": em if "@" in em else "", "mobile": mo, "person": str(x.get(prc, "") if prc else "").strip(),
                                     "source": r["source"], "file": r["file"]})
        elif r["kind"] == "gmail" and r.get("party"):
            try: head = open(p, encoding="utf-8", errors="ignore").read(3000)
            except Exception: continue
            m = re.search(r"^From:\s*(.*)$", head, re.M)
            if not m: continue
            fr = m.group(1); em = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", fr)
            if not em or is_own(em.group(0), own): continue
            nm = re.sub(r"<.*?>|\"", "", fr).strip()
            sugg.append({"party": r["party"], "email": em.group(0), "name": nm if "@" not in nm else "", "file": r["file"], "date": ""})
    cols = ["party", "email", "mobile", "person", "source", "file"]
    write_csv(pd.DataFrame(regs, columns=cols).drop_duplicates(["party", "email", "mobile"]), cdir(cid, "evidence", "contact_registers.csv"))
    g = pd.DataFrame(sugg, columns=["party", "email", "name", "file", "date"])
    if len(g): g = g.groupby(["party", "email"], as_index=False).agg(name=("name", "first"), file=("file", "first"), date=("date", "first"), n=("file", "count")).sort_values("n", ascending=False)
    write_csv(g, cdir(cid, "evidence", "gmail_contact_suggestions.csv"))

def coverage(cid):
    """Per evidence type: Real (files indexed) / Missing / Not needed (only used by N/A use cases)."""
    from common import rules
    cfg = evidence_cfg(cid); idx = read_csv(cdir(cid, "evidence", "evidence_index.csv"))
    na = set((rules(cid).get("applicability") or {}).keys())
    out = []
    for k, v in cfg["types"].items():
        ok = idx[(idx["type"] == k) & (idx["status"] == "ok")] if not idx.empty else idx
        real = ok[ok["label"] == "Real"] if len(ok) else ok
        used = [u for u in v.get("used_by", []) if u not in na]
        status = "Not needed" if not used else ("Real" if len(real) else "Missing")
        out.append({"type": k, "name": v["name"], "used_by": used, "proves": v.get("not_needed_reason") if status == "Not needed" and v.get("not_needed_reason") else v["proves"], "status": status, "real_files": int(len(real)),
                    "parties_matched": int(real["party"].astype(bool).sum()) if len(real) else 0})
    return out

if __name__ == "__main__":
    for c in ([sys.argv[1]] if len(sys.argv) > 1 else company_ids()):
        d = build(c); print(c, len(d), "files indexed"); print(pd.DataFrame(coverage(c))[["type", "status", "real_files"]].to_string())
