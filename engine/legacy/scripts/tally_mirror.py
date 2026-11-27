#!/usr/bin/env python3
"""
tally_mirror.py - universal, discovery-driven, lossless copy of everything a company keeps in Tally.

No field, master type or voucher type is named in this file. Tally itself says what exists:
  1. DISCOVER  - a light voucher census (GUID, date, type, AlterID of every voucher) and the list of object types this
                 Tally release knows (the CMPINFO block Tally returns with every export).
  2. EXTRACT   - masters: Tally's own "All Masters" export (every master of every type, every field, every sub-list and
                 every user-defined field); if a company is too large for one answer, each object type is exported on
                 its own. Vouchers: every voucher in full (all fields, all nested lists: ledger entries, bills, items,
                 batches, cost centres, GST, e-invoice, UDFs ...) in date windows sized from the census so any company
                 size works. After the first full copy only new / edited vouchers are fetched (AlterID), deletions come
                 from the census, and a full re-read runs once a month.
  3. STORE     - mirror/raw/<run>/        Tally's answers, gzip, never re-fetched (bank account numbers masked)
                 mirror/objects/           one JSON object per master / voucher, complete nested structure (jsonl.gz)
                 mirror/tables/            a table for every object type and every list Tally returned, columns created
                                           from whatever tags appear (csv.gz; vouchers partitioned by month)
                 mirror/catalogue.json     every field at every level: how often Tally gave it, how often it is filled,
                                           sample values, user-defined or not -> "what does this company keep"
                 mirror/state.json         census, last AlterID, runs, sizes
Read-only: every request goes through tally_connector.post(), which refuses anything that is not an Export.
Standard library only (runs inside agent.py on the Tally PC). A failure never touches the existing connector's data.

Usage (Windows PC):  python scripts/tally_mirror.py --company "<Tally company name>" [--mode auto|full|incremental|discover]
"""
import argparse, csv, datetime as dt, gzip, hashlib, io, json, lzma, os, re, shutil, sys, time
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import tally_connector as tc

# Safety first: full vouchers are heavy for Tally (a few hundred in one request can stop TallyPrime with a memory error).
# Batches start small and grow only while Tally answers quickly; any error stops the whole run at once (progress is kept).
START_BATCH, MAX_BATCH, MIN_BATCH = 10, 200, 1
GROW_IF_MB, GROW_IF_SECS = 4, 60          # grow while answers stay small; time is mostly Tally scanning, not batch size
STOP_FILE = os.path.join(tc.ROOT, "inbox", "MIRROR_STOP")
# Storage: objects/ (complete data, jsonl.gz) is the store every use case reads; tables/ are flat views of it. Tally's raw
# XML (very wordy: ~10x the objects) is only a short-term audit trail: xz-compressed and kept for the last RAW_KEEP_RUNS runs.
RAW_KEEP_RUNS = 3
# Master types every TallyPrime release accepts as a collection. Other types are taken only from
# the "All Masters" export - asking Tally for a type it does not know pops an "Incorrect Object Type" error in Tally.
SAFE_MASTER_TYPES = ["Group", "Ledger", "CostCategory", "CostCentre", "Budget", "VoucherType", "Currency", "Unit", "Godown",
                     "StockGroup", "StockCategory", "StockItem", "AttendanceType", "TaxUnit", "GSTClassification"]
ALL_MASTERS_LIMIT = 5000                  # above this many ledgers + stock items, masters are exported type by type in chunks
MASTER_CHUNK = 500
VCH_FETCH = "AllLedgerEntries.*, AllInventoryEntries.*, LedgerEntries.*, InventoryEntries.*"
MASK_TAG = re.compile(r"ACCOUNTNUMBER|ACCOUNTNO$|ACCNUMBER|ACCOUNTNUM$|^BANKDETAILS$", re.I)   # bank account numbers are never stored in full
SKIP_TYPES = {"VOUCHER", "COMPANY"}       # vouchers are fetched separately; the company comes with All Masters


def say(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- requests
def _env(kind, ident, company, tdl="", frm=None, to=None, extra_sv=""):
    sv = "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
    if company: sv += f"<SVCURRENTCOMPANY>{tc.esc(company)}</SVCURRENTCOMPANY>"
    if frm: sv += f'<SVFROMDATE TYPE="Date">{tc.tally_d(frm)}</SVFROMDATE>'
    if to: sv += f'<SVTODATE TYPE="Date">{tc.tally_d(to)}</SVTODATE>'
    t = f"<TDL><TDLMESSAGE>{tdl}</TDLMESSAGE></TDL>" if tdl else ""
    return (f"<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>{kind}</TYPE><ID>{tc.esc(ident)}</ID></HEADER>"
            f"<BODY><DESC><STATICVARIABLES>{sv}{extra_sv}</STATICVARIABLES>{t}</DESC></BODY></ENVELOPE>")


def _coll(name, typ, inner, company, frm=None, to=None, filt=None):
    f = "<FILTERS>MFilt</FILTERS>" if filt else ""
    tdl = f'<COLLECTION NAME="{name}" ISMODIFY="No"><TYPE>{typ}</TYPE>{inner}{f}</COLLECTION>'
    if filt: tdl += f'<SYSTEM TYPE="Formulae" NAME="MFilt">{tc.esc(filt)}</SYSTEM>'
    return _env("Collection", name, company, tdl, frm, to)


def req_census(company, frm, to):
    return _coll("MCensus", "Voucher", "".join(f"<NATIVEMETHOD>{m}</NATIVEMETHOD>" for m in ("Date", "VoucherTypeName", "AlterId", "MasterId")),
                 company, frm, to)


def req_all_masters(company):
    return _env("Data", "List of Accounts", company, extra_sv="<ACCOUNTTYPE>All Masters</ACCOUNTTYPE>")


def req_type(company, typ, filt=None):
    return _coll("MType", typ, "<NATIVEMETHOD>*</NATIVEMETHOD>", company, filt=filt)


def req_bills(company, frm, to):
    """Tally's own bill-wise outstanding (opening bills + every allocation, as Tally computes it) for the full period."""
    fl = ("Name", "Parent", "BillDate", "OpeningBalance", "ClosingBalance", "BillCreditPeriod", "BillDueDate")
    return _coll("MBills", "Bill", "".join(f"<NATIVEMETHOD>{m}</NATIVEMETHOD>" for m in fl), company, frm, to)


def req_type_ids(company, typ):
    return _coll("MIds", typ, "<NATIVEMETHOD>Name</NATIVEMETHOD><NATIVEMETHOD>MasterId</NATIVEMETHOD>", company)


def req_vouchers(company, frm, to, masterids):
    """Exactly these vouchers, in full. TallyPrime behaviour this relies on: a Voucher collection ignores SVTODATE (it returns
    everything from SVFROMDATE to the last voucher, so a short window can return the whole history and overload Tally) and
    date filters inside the collection return nothing; a MasterId filter works; and only the full books period (the one
    the census used) reliably contains every voucher - a narrower SVFROMDATE can drop whole batches.
    So every request covers the full period and names its vouchers by MasterId (from the census)."""
    f = " OR ".join(f"$MasterId = {int(m)}" for m in masterids)
    return _coll("MVch", "Voucher", f"<FETCH>*, {VCH_FETCH}</FETCH>", company, frm, to, f)


class Stop(Exception):
    """Tally stopped answering (or the owner asked to stop): end the run now, keep everything already stored."""


# ---------------------------------------------------------------- XML -> objects (lossless, generic)
def _clean(raw: bytes) -> str:
    """Tally bytes -> parseable text. Keeps user-defined fields as UDF_<NAME> (the existing connector drops the prefix)."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"): txt = raw.decode("utf-16")
    elif len(raw) > 3 and raw[1:2] == b"\x00": txt = raw.decode("utf-16-le", errors="replace")
    else:
        try: txt = raw.decode("utf-8")
        except UnicodeDecodeError: txt = raw.decode("latin-1")
    txt = re.sub(r"<(/?)UDF:", r"<\1UDF_", txt)
    txt = re.sub(r"<(/?)[A-Za-z]+:([A-Za-z_])", r"<\1\2", txt)
    txt = re.sub(r'\sxmlns:[A-Za-z]+="[^"]*"', "", txt)
    def fix(m):
        g = m.group(1); n = int(g[1:], 16) if g.startswith("x") else int(g)
        return "" if (n < 32 and n not in (9, 10, 13)) else m.group(0)
    txt = tc.CTRL.sub(fix, txt)
    return tc.RAWCTRL.sub("", txt)


def _mask(tag, val):
    if val and MASK_TAG.search(tag) and len(val) > 4:
        return "XXXX" + val[-4:] + "#" + hashlib.sha1(val.encode()).hexdigest()[:8]
    return val


class Catalogue:
    """path -> {"n": objects at this path, "fields": {tag: [seen, filled, [samples]]}}"""
    def __init__(self, old=None):
        self.c = {}

    def merge(self, other):
        for p, d in other.c.items():
            n = self.node(p); n["n"] += d["n"]
            for t, v in d["fields"].items():
                f = n["fields"].setdefault(t, [0, 0, []]); f[0] += v[0]; f[1] += v[1]
                for x in v[2]:
                    if len(f[2]) < 3 and x not in f[2]: f[2].append(x)

    def node(self, path):
        return self.c.setdefault(path, {"n": 0, "fields": {}})

    def field(self, path, tag, val):
        f = self.node(path)["fields"].setdefault(tag, [0, 0, []])
        f[0] += 1
        if val:
            f[1] += 1
            if len(f[2]) < 3 and val not in f[2]: f[2].append(val[:60])

    def to_json(self):
        out = {}
        for p, d in sorted(self.c.items()):
            out[p] = {"objects": d["n"], "fields": {t: {"given": v[0], "filled": v[1], "fill_pct": round(100 * v[1] / v[0], 1) if v[0] else 0,
                                                        "samples": v[2], "udf": t.startswith("UDF_")}
                                                    for t, v in sorted(d["fields"].items())}}
        return out


def el2obj(el, path, cat):
    """Element -> dict. Scalars: tag -> text (empty ones left out, but counted in the catalogue).
    *.LIST children -> name -> [dict, ...]. Attributes -> "@attr". Repeated scalar tags -> list."""
    cat.node(path)["n"] += 1
    o = {}
    for k, v in el.attrib.items():
        if v: o["@" + k] = v
    for ch in el:
        tag = ch.tag
        if tag.endswith(".LIST"):
            name = tag[:-5]; sub = el2obj(ch, path + "." + name, cat)
            if sub: o.setdefault(name, []).append(sub)
        elif len(ch):
            sub = el2obj(ch, path + "." + tag, cat)
            if sub: o[tag] = sub
        else:
            val = _mask(tag, (ch.text or "").strip())
            cat.field(path, tag, val)
            if val:
                if tag in o:
                    o[tag] = (o[tag] if isinstance(o[tag], list) else [o[tag]]) + [val]
                else:
                    o[tag] = val
    return o


def objects_in(text, cat, want=None, keep=None):
    """Every top-level Tally object in an export answer: masters (under TALLYMESSAGE or COLLECTION) and vouchers."""
    root = ET.fromstring(text)
    holders = [e for e in root.iter() if e.tag in ("TALLYMESSAGE", "COLLECTION")]
    out = []
    for h in holders:
        for el in list(h):
            if not len(el) and not el.attrib: continue
            t = el.tag
            if t in ("CMPINFO",) or (want and t not in want): continue
            c2 = Catalogue(); o = el2obj(el, t, c2)
            if keep is None or keep(t, o):
                cat.merge(c2); out.append((t, o))
    return out


def cmpinfo_types(text):
    m = re.search(r"<CMPINFO>(.*?)</CMPINFO>", text, re.S)
    return re.findall(r"<([A-Z0-9_.]+)>", m.group(1)) if m else []


def okey(t, o):
    return o.get("GUID") or o.get("@REMOTEID") or (t + "|" + str(o.get("@NAME") or o.get("NAME") or o.get("MASTERID") or ""))


# ---------------------------------------------------------------- flattening into tables
def flatten(t, o, key, tables, parent_idx=""):
    """One row per object in table <t>; every list becomes table <t>.<LIST> with _key, _idx, _parent."""
    row = {"_key": key}
    if parent_idx: row["_idx"] = parent_idx
    def scal(prefix, d):
        for k, v in d.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                for i, sub in enumerate(v, 1):
                    flatten(f"{t}.{prefix}{k}", sub, key, tables, f"{parent_idx}.{i}" if parent_idx else str(i))
            elif isinstance(v, dict):
                scal(prefix + k + ".", v)
            else:
                row[prefix + k] = " | ".join(v) if isinstance(v, list) else v
    scal("", o)
    tables.setdefault(t, []).append(row)


def write_table(path, rows):
    cols = []
    seen = set()
    for r in rows:
        for c in r:
            if c not in seen: seen.add(c); cols.append(c)
    front = [c for c in ("_key", "_idx") if c in seen]
    cols = front + sorted(c for c in cols if c not in front)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with gzip.open(path + ".tmp", "wt", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols); w.writeheader(); w.writerows(rows)
    os.replace(path + ".tmp", path)


# ---------------------------------------------------------------- store helpers
def jread(p, d):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return d


def jwrite(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f: json.dump(o, f, indent=1, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def read_jsonl(p):
    out = {}
    if os.path.exists(p):
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                d = json.loads(line); out[d["_key"]] = d
    return out


def write_jsonl(p, objs):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with gzip.open(p + ".tmp", "wt", encoding="utf-8") as f:
        for k in sorted(objs): f.write(json.dumps(objs[k], ensure_ascii=False) + "\n")
    os.replace(p + ".tmp", p)


class Mirror:
    def __init__(self, company, cfg=None):
        self.company = company; self.cfg = cfg or tc.settings()
        self.dir = os.path.join(tc.company_dir(company), "mirror")
        self.state = jread(os.path.join(self.dir, "state.json"), {})
        self.cat = Catalogue()
        self.run_id = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
        self.rawdir = os.path.join(self.dir, "raw", self.run_id)
        self.log = {"run_id": self.run_id, "company": company, "started_at": dt.datetime.now().isoformat(timespec="seconds"),
                    "requests": 0, "bytes": 0, "errors": [], "notes": []}

    # -- one request, saved raw (gzip, masked)
    def ask(self, name, xml, timeout=None):
        if os.path.exists(STOP_FILE): raise Stop("stopped on request (inbox/MIRROR_STOP)")
        t0 = time.time()
        try:
            raw, _ = tc.post(xml, dict(self.cfg, retries=1), timeout=timeout or 600)   # never re-send a heavy request
        except tc.TallyError as e:
            raise Stop(f"Tally stopped answering during '{name}' ({str(e)[:160]}). Run stopped to protect Tally; progress is kept.")
        text = _clean(raw); tc.check_body(text)
        os.makedirs(self.rawdir, exist_ok=True)
        masked = re.sub(r"(<([A-Z_]+)>)([^<]{5,})(</\2>)", lambda m: m.group(1) + _mask(m.group(2), m.group(3)) + m.group(4) if MASK_TAG.search(m.group(2)) else m.group(0), text)
        with lzma.open(os.path.join(self.rawdir, name + ".xml.xz"), "wt", encoding="utf-8", preset=6) as f: f.write(masked)
        self.log["requests"] += 1; self.log["bytes"] += len(raw)
        self.last = (len(raw) / 1e6, time.time() - t0)
        say(f"  {name}: {len(raw)/1e6:.1f} MB in {time.time()-t0:.1f}s")
        return text

    # ---------------- 1. discover
    def census(self, frm, to):
        text = self.ask("census", req_census(self.company, frm, to), timeout=900)
        self.types_known = cmpinfo_types(text)
        root = ET.fromstring(text); C = {}
        tops = [el for h in root.iter() if h.tag in ("COLLECTION", "TALLYMESSAGE") for el in h if el.tag == "VOUCHER"]
        for v in tops:
            g = (v.findtext("GUID") or v.get("REMOTEID") or "").strip()
            if not g or not re.fullmatch(r"\d{8}", (v.findtext("DATE") or "").strip()): continue
            C[g] = {"date": (v.findtext("DATE") or "").strip(), "type": (v.findtext("VOUCHERTYPENAME") or v.get("VCHTYPE") or "").strip(),
                    "alterid": int((v.findtext("ALTERID") or "0").strip() or 0), "masterid": int((v.findtext("MASTERID") or "0").strip() or 0)}
        return C

    # ---------------- 2a. masters
    def masters(self):
        objs, how = {}, "all_masters"
        ids = {}
        for typ in ("Ledger", "StockItem"):                     # light size check before the big export
            t = self.ask("count_" + typ.lower(), req_type_ids(self.company, typ), timeout=300)
            ids[typ] = sorted(int(x) for x in re.findall(r"<MASTERID[^>]*>\s*(\d+)\s*<", t))
        big = sum(len(v) for v in ids.values()) > ALL_MASTERS_LIMIT or self.state.get("masters_route") == "per_type"
        try:
            if big: raise RuntimeError(f"{sum(len(v) for v in ids.values())} ledgers + stock items: exported type by type")
            text = self.ask("masters_all", req_all_masters(self.company), timeout=1800)
            for t, o in objects_in(text, self.cat):
                o["_key"] = okey(t, o); o["_type"] = t; objs.setdefault(t, {})[o["_key"]] = o
        except Stop: raise
        except Exception as e:
            self.log["notes"].append(f"All Masters export failed ({str(e)[:150]}); exporting each object type on its own")
            how = "per_type"
        if how == "per_type":
            objs = {}; self.state["masters_route"] = "per_type"
            self.log["notes"].append("per-type master export: sub-lists that only the All Masters export carries may be missing")
            for typ in SAFE_MASTER_TYPES:
                try:
                    if typ in ids and len(ids[typ]) > MASTER_CHUNK:
                        mids = ids[typ]; parts = [(mids[i], mids[min(i + MASTER_CHUNK, len(mids)) - 1]) for i in range(0, len(mids), MASTER_CHUNK)]
                        texts = [self.ask(f"master_{typ.lower()}_{a}", req_type(self.company, typ, f"$MasterId >= {a} AND $MasterId <= {b}"), timeout=900) for a, b in parts]
                    else:
                        texts = [self.ask("master_" + typ.lower(), req_type(self.company, typ), timeout=900)]
                    for text in texts:
                        for t, o in objects_in(text, self.cat, want={typ.upper()}):
                            o["_key"] = okey(t, o); o["_type"] = t; objs.setdefault(t, {})[o["_key"]] = o
                except Stop: raise
                except Exception as e:
                    self.log["errors"].append({"step": "master_" + typ, "error": str(e)[:200]})
        try:                                            # computed by Tally: bill-wise outstanding (not a master; kept beside them)
            text = self.ask("bills", req_bills(self.company, self.frm, self.to), timeout=900)
            for t, o in objects_in(text, self.cat, want={"BILL"}):
                k = (o.get("PARENT") or "") + "|" + (o.get("@NAME") or o.get("NAME") or "")
                o["_key"] = k; o["_type"] = "BILL"; objs.setdefault("BILL", {})[k] = o
        except Stop: raise
        except Exception as e:
            self.log["notes"].append(f"bill-wise outstanding not read ({str(e)[:120]}); derived from vouchers instead")
        for t, d in objs.items():
            write_jsonl(os.path.join(self.dir, "objects", "masters", f"{t}.jsonl.gz"), d)
            tables = {}
            for k, o in d.items(): flatten(t, {x: y for x, y in o.items() if not x.startswith("_")}, k, tables)
            for tn, rows in tables.items(): write_table(os.path.join(self.dir, "tables", "masters", f"{tn}.csv.gz"), rows)
        return {t: len(d) for t, d in objs.items()}, how

    # ---------------- 2b. vouchers (small adaptive batches, crash-safe, resumable)
    def fetch_vouchers(self, todo, census, deleted):
        """todo: {guid: census row}. Batches of vouchers named by MasterId, in date order, never across a month; the batch
        size adapts to how Tally copes. Each month is stored as soon as it is complete. The batch that was in flight when
        Tally died is remembered: next run it is asked one voucher at a time and a voucher that crashes Tally on its own
        is listed as unexportable (never guessed)."""
        order = sorted((v["date"], v["masterid"], k) for k, v in todo.items() if v.get("masterid"))
        bad = set(self.state.get("unexportable") or [])
        crashed = set((self.state.get("in_flight") or {}).get("guids") or [])
        batch = START_BATCH; got_total = 0; buf = {}; months_done = []; cur_month = None
        def save_state(): jwrite(os.path.join(self.dir, "state.json"), self.state)
        def flush():
            nonlocal buf, deleted
            if buf or deleted:
                months_done.extend(self.store_vouchers(buf, deleted, census))
                alt = self.state.setdefault("census_alter", {}); dts = self.state.setdefault("census_dates", {})
                for k in buf: alt[k] = census[k]["alterid"]; dts[k] = census[k]["date"]
                save_state()
            buf = {}; deleted = []
        i = 0
        try:
            while i < len(order):
                m = order[i][0][:6]; j = i
                while j < len(order) and order[j][0][:6] == m and j - i < batch: j += 1
                chunk = [x for x in order[i:j] if x[2] not in bad]
                if cur_month and m != cur_month: flush()
                cur_month = m
                single = [x for x in chunk if x[2] in crashed]
                for d, mid, k in single:                   # this voucher was in a batch that crashed Tally: one at a time
                    if len(crashed) == 1:                  # it alone was in flight when Tally died: do not ask again
                        bad.add(k); crashed.discard(k); continue
                    self.state["in_flight"] = {"guids": [k]}; save_state()
                    text = self.ask(f"voucher_{mid}", req_vouchers(self.company, self.frm, self.to, [mid]), timeout=300)
                    self.state["in_flight"] = {}; crashed.discard(k)
                    got_total += self._take(text, {k}, buf, 1)
                rest = [x for x in chunk if x not in single]
                if rest:
                    self.state["in_flight"] = {"guids": [x[2] for x in rest]}; save_state()
                    text = self.ask(f"vouchers_{rest[0][0]}_{rest[0][1]}_{len(rest)}", req_vouchers(self.company, self.frm, self.to, [x[1] for x in rest]), timeout=600)
                    self.state["in_flight"] = {}
                    got_total += self._take(text, {x[2] for x in rest}, buf, len(rest))
                    mb, secs = getattr(self, "last", (0, 0))
                    batch = min(MAX_BATCH, int(batch * 1.5) + 1) if (mb < GROW_IF_MB and secs < GROW_IF_SECS) else max(MIN_BATCH, batch // 2)
                i = j
        except Stop as e:
            if "MIRROR_STOP" in str(e): self.state["in_flight"] = {}    # stopped on request, not a crash
            flush(); save_state(); raise                 # keep every voucher already received
        flush()
        self.state["unexportable"] = sorted(bad); self.state["in_flight"] = {}
        if bad: self.log["errors"].append({"step": "vouchers", "error": f"{len(bad)} voucher(s) crashed Tally when exported in full; listed in state.json > unexportable (summary data still comes from the census)"})
        return got_total, sorted(set(months_done))

    def _take(self, text, want, buf, n):
        """Keep the vouchers asked for. Far more than asked = Tally ignored the window: stop before anything heavier is sent."""
        seen = len(re.findall(r"<VOUCHER[ >]", text))
        if seen > 3 * n + 5:
            raise Stop(f"Tally returned {seen} vouchers for a request of {n}: the date window was not applied. Run stopped to protect Tally.")
        k0 = len(buf)
        for t, o in objects_in(text, self.cat, want={"VOUCHER"}, keep=lambda t, o: okey(t, o) in want and okey(t, o) not in buf):
            k = okey(t, o); o["_key"] = k; o["_type"] = "VOUCHER"; buf[k] = o
        return len(buf) - k0

    def store_vouchers(self, changed, deleted, census):
        """Month partitions: objects/vouchers/YYYY-MM.jsonl.gz + tables/vouchers/YYYY-MM/<table>.csv.gz (only touched months)."""
        months = {}
        for k, o in changed.items(): months.setdefault(o["DATE"][:4] + "-" + o["DATE"][4:6], {})[k] = o
        for k in deleted:
            d = (self.state.get("census_dates") or {}).get(k, "")
            if d: months.setdefault(d[:4] + "-" + d[4:6], {})
        for m, objs in months.items():
            p = os.path.join(self.dir, "objects", "vouchers", f"{m}.jsonl.gz")
            cur = read_jsonl(p); cur.update(objs)
            for k in deleted: cur.pop(k, None)
            cur = {k: v for k, v in cur.items() if k in census}
            write_jsonl(p, cur)
            tables = {}
            for k, o in cur.items(): flatten("VOUCHER", {x: y for x, y in o.items() if not x.startswith("_")}, k, tables)
            for tn, rows in tables.items(): write_table(os.path.join(self.dir, "tables", "vouchers", m, f"{tn}.csv.gz"), rows)
        return sorted(months)

    def rebuild_catalogue_for_vouchers(self, months_written=None):
        """Voucher part of the catalogue = every stored voucher (all months), so counts and fill rates describe all data.
        Fields Tally gave but left empty (seen while parsing this run) are kept with filled 0."""
        base = os.path.join(self.dir, "objects", "vouchers")
        given = {p: d for p, d in self.cat.c.items() if p == "VOUCHER" or p.startswith("VOUCHER.")}
        for p in given: self.cat.c.pop(p)
        if os.path.isdir(base):
            for fn in sorted(os.listdir(base)):
                if not fn.endswith(".jsonl.gz"): continue
                for o in read_jsonl(os.path.join(base, fn)).values():
                    self._cat_obj("VOUCHER", o)
        for p, d in given.items():
            n = self.cat.node(p)
            for t, v in d["fields"].items():
                if t not in n["fields"]: n["fields"][t] = [v[0], 0, []]

    def _cat_obj(self, path, o):
        self.cat.node(path)["n"] += 1
        for k, v in o.items():
            if k.startswith("_") or k.startswith("@"): continue
            if isinstance(v, list) and v and isinstance(v[0], dict):
                for sub in v: self._cat_obj(path + "." + k, sub)
            elif isinstance(v, dict): self._cat_obj(path + "." + k, v)
            else: self.cat.field(path, k, " | ".join(v) if isinstance(v, list) else v)

    # ---------------- run
    def run(self, mode="auto", frm=None, to=None):
        today = dt.date.today().strftime("%Y%m%d")
        frm = frm or self.state.get("books_from")
        if not frm:
            rows = tc.cmd_companies(self.cfg, quiet=True)
            bf = next((r.get("BOOKSFROM") for r in rows if r.get("NAME") == self.company), "") or ""
            frm = tc.tdate(bf).replace("-", "") if bf else "20000401"
            self.state["books_from"] = frm
        to = to or today
        self.frm, self.to = frm, to
        say(f"Mirror of '{self.company}' {frm}-{to}")
        try:
            census = self.census(frm, to)
        except Stop as e:
            self.log["errors"].append({"step": "census", "error": str(e)}); return self.abort(str(e))
        stored_alter = int(self.state.get("max_alterid") or 0)
        full = mode == "full" or not self.state.get("last_full_at") or \
               (mode == "auto" and str(self.state.get("last_full_at", ""))[:7] != dt.date.today().strftime("%Y-%m"))
        if mode == "discover":
            self.log["discover_only"] = True
            return self.finish(census, {}, [], {}, "discover")
        try:
            masters, how = self.masters()
        except Stop as e:
            self.log["errors"].append({"step": "masters", "error": str(e)}); return self.abort(str(e))
        old_dates = self.state.get("census_dates") or {}
        old_alter = self.state.get("census_alter") or {}
        fp = self.state.get("full_pass") or {}
        if full and fp.get("started", "")[:7] == dt.date.today().strftime("%Y-%m"):
            done = set(fp.get("done", []))                         # resume this month's full pass where it stopped
        elif full:
            self.state["full_pass"] = fp = {"started": dt.datetime.now().isoformat(timespec="seconds"), "done": []}; done = set()
        if full:
            todo = {k: v for k, v in census.items() if k not in done or v["alterid"] > old_alter.get(k, 0)}
        else:
            todo = {k: v for k, v in census.items() if k not in old_alter or v["alterid"] > old_alter.get(k, 0)}
        todo = {k: v for k, v in todo.items() if k not in set(self.state.get("unexportable") or []) or v["alterid"] > old_alter.get(k, 0)}
        deleted = [k for k in old_dates if k not in census]
        say(f"  {len(census)} vouchers in Tally; fetching {len(todo)}; {len(deleted)} deleted since last run")
        stopped = ""
        try:
            n_got, months = self.fetch_vouchers(todo, census, deleted)
        except Stop as e:
            stopped = str(e); n_got, months = 0, []
            self.log["errors"].append({"step": "vouchers", "error": stopped})
        if full:
            alt = self.state.get("census_alter") or {}
            fp["done"] = sorted(k for k in census if k in alt and alt[k] == census[k]["alterid"])
            self.state["full_pass"] = fp
        self.rebuild_catalogue_for_vouchers(months)
        alt = self.state.get("census_alter") or {}
        missing = [k for k in todo if alt.get(k) != census[k]["alterid"] and k not in set(self.state.get("unexportable") or [])]
        if missing and not stopped: self.log["errors"].append({"step": "vouchers", "error": f"{len(missing)} voucher(s) in the census were not received; fetched again next run"})
        return self.finish(census, masters, months, {"n": n_got}, "full" if full else "incremental", how, missing, stopped)

    def housekeep(self):
        """Keep Tally's raw answers only for the last RAW_KEEP_RUNS runs (everything in them is already in objects/);
        record how much space each layer uses."""
        base = os.path.join(self.dir, "raw"); freed = 0
        if os.path.isdir(base):
            runs = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
            for d in runs[:-RAW_KEEP_RUNS]:
                p = os.path.join(base, d)
                freed += sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(p) for f in fs)
                shutil.rmtree(p, ignore_errors=True)
        def size(sub):
            p = os.path.join(self.dir, sub)
            return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(p) for f in fs) if os.path.isdir(p) else 0
        st = {k: round(size(k) / 1e6, 2) for k in ("raw", "objects", "tables")}
        st["total_mb"] = round(sum(st.values()), 2); st["raw_freed_mb"] = round(freed / 1e6, 2)
        self.state["storage_mb"] = st; self.log["storage_mb"] = st
        return st

    def abort(self, why):
        self.state["last_run_at"] = dt.datetime.now().isoformat(timespec="seconds"); self.state["last_error"] = why
        jwrite(os.path.join(self.dir, "state.json"), self.state)
        self.log.update({"finished_at": self.state["last_run_at"], "status": "STOPPED", "stopped": why})
        os.makedirs(os.path.join(self.dir, "runs"), exist_ok=True); jwrite(os.path.join(self.dir, "runs", self.run_id + ".json"), self.log)
        say("  " + why); return self.log

    def finish(self, census, masters, months, got, kind, how="", missing=(), stopped=""):
        miss = set(missing)
        alter = {k: a for k, a in (self.state.get("census_alter") or {}).items() if k in census}   # only what is really stored
        by_type, by_month = {}, {}
        for v in census.values():
            by_type[v["type"]] = by_type.get(v["type"], 0) + 1; by_month[v["date"][:6]] = by_month.get(v["date"][:6], 0) + 1
        if kind != "discover":
            catp = os.path.join(self.dir, "catalogue.json")
            oldcat = jread(catp, {})
            newcat = self.cat.to_json()
            if True:                        # months not fetched in this run are re-read from storage (filled values only): keep what Tally exposed before
                for p, d in (oldcat.get("paths") or {}).items():
                    if p not in newcat: newcat[p] = d; continue
                    for f, v in d["fields"].items():
                        if f not in newcat[p]["fields"]: newcat[p]["fields"][f] = dict(v, filled=0, fill_pct=0, samples=[], note="given by Tally earlier, empty in the data read now")
            jwrite(catp, {"company": self.company, "built_at": dt.datetime.now().isoformat(timespec="seconds"), "paths": newcat})
        self.state.update({"company": self.company, "last_run_at": dt.datetime.now().isoformat(timespec="seconds"), "last_run_kind": kind,
                           "object_types_known": getattr(self, "types_known", []), "vouchers_in_tally": len(census),
                           "voucher_types": dict(sorted(by_type.items(), key=lambda x: -x[1])), "vouchers_by_month": dict(sorted(by_month.items()))})
        if kind != "discover":
            self.state.update({"census_alter": alter, "census_dates": {k: d for k, d in (self.state.get("census_dates") or {}).items() if k in census},
                               "max_alterid": max(alter.values()) if alter else 0, "masters": masters or self.state.get("masters", {}),
                               "masters_method": how or self.state.get("masters_method", "")})
            if kind == "full" and not miss and not stopped: self.state["last_full_at"] = self.state["last_run_at"]
            self.state["last_error"] = stopped
        self.log.update({"finished_at": dt.datetime.now().isoformat(timespec="seconds"), "kind": kind, "vouchers_fetched": got.get("n", 0) if isinstance(got, dict) else len(got),
                         "vouchers_stored": len(alter), "vouchers_in_tally": len(census), "months_written": months, "masters": masters,
                         "status": "STOPPED" if stopped else ("OK" if not self.log["errors"] else "PARTIAL")})
        jwrite(os.path.join(self.dir, "state.json"), self.state)
        os.makedirs(os.path.join(self.dir, "runs"), exist_ok=True)
        try: self.housekeep()
        except Exception as e: self.log["notes"].append(f"housekeeping skipped: {e}")
        jwrite(os.path.join(self.dir, "state.json"), self.state)
        jwrite(os.path.join(self.dir, "runs", self.run_id + ".json"), self.log)
        say(f"  done: {self.log['status']}, {self.log['requests']} requests, {self.log['bytes']/1e6:.1f} MB from Tally")
        return {k: v for k, v in self.log.items() if k != "notes"} | {"notes": self.log["notes"][:20]}


def run(company, mode="auto", frm=None, to=None):
    return Mirror(company).run(mode, frm, to)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--company", required=True); ap.add_argument("--mode", default="auto", choices=["auto", "full", "incremental", "discover"])
    ap.add_argument("--from", dest="frm"); ap.add_argument("--to")
    a = ap.parse_args()
    print(json.dumps(run(a.company, a.mode, a.frm, a.to), indent=1)[:3000])
