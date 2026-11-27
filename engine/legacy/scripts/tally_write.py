"""tally_write.py - approved write-back to TallyPrime (owner-approved write-back, Action Hub only).

Only two kinds of entry can ever be written, and only for companies listed in config/tally_write.json:
  set_credit_limit  - alter ONE customer ledger's credit limit (nothing else on the ledger changes; checked after)
  reverse_voucher   - post ONE Journal that exactly reverses a duplicate voucher (same ledgers, opposite amounts,
                      same bills), dated on the original date unless the approver chose another date
Nothing is ever deleted, cancelled or altered in an existing voucher.

Flow:  Action Hub approval (dashboard)  ->  Claude run: `queue` writes inbox/tally_writes/pending/<id>.json
       ->  Windows Tally agent (every 5 min): `process` posts it to Tally, reads it back, writes inbox/tally_writes/done/<id>.json
       ->  Claude run: `results` reports it back to the Action Hub.
Every write and its verification is appended to logs/tally_writes.jsonl. A job id is never posted twice.

The `process` part uses the standard library only (it runs on the Windows agent's Python).
CLI:
  python scripts/tally_write.py queue <actions export folder> --companies a,b     (Claude run, after the store export)
  python scripts/tally_write.py results                                           (Claude run: finished jobs not yet reported)
  python scripts/tally_write.py ack <job id>                                      (after the Action Hub was updated)
  python scripts/tally_write.py test-credit-limit <company id> "<ledger>" <limit>   (one-off test, logged as a test)
  python scripts/tally_write.py test-reversal <company id> <voucher_key> [optional]  (one-off test; 'optional' = memo voucher)
"""
import datetime as dt, glob, hashlib, html, json, os, re, sys, time, urllib.request, urllib.error, socket

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
CFG = os.path.join(ROOT, "config", "tally_write.json")
PEND = os.path.join(ROOT, "inbox", "tally_writes", "pending")
DONE = os.path.join(ROOT, "inbox", "tally_writes", "done")
LOG = os.path.join(ROOT, "logs", "tally_writes.jsonl")
REPORTED = os.path.join(ROOT, "logs", "tally_writes_reported.json")
OPS = ("set_credit_limit", "reverse_voucher")


def _now(): return dt.datetime.now().isoformat(timespec="seconds")
def jread(p, d=None):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return {} if d is None else d
def jwrite(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f: json.dump(o, f, indent=2, ensure_ascii=False)
    os.replace(p + ".tmp", p)
def logline(o):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f: f.write(json.dumps(o, ensure_ascii=False) + "\n")
def cfg(): return jread(CFG, {"enabled_companies": [], "allowed_ops": [], "max_amount": 100000})
def done_ids():
    out = set()
    try:
        with open(LOG, encoding="utf-8") as f:
            for l in f:
                try:
                    o = json.loads(l)
                    if o.get("event") == "result" and o.get("status") == "Posted": out.add(o["id"])
                except Exception: pass
    except FileNotFoundError: pass
    return out
def esc(s): return html.escape(str(s), quote=True)
def money(x): return f"{float(x):.2f}"
def job_id(company, finding, op, params):
    return hashlib.sha1(json.dumps([company, finding, op, params], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


# ------------------------------------------------------------------ XML (Import) builders - the only write requests that exist
def _env(company, report, body):
    return ("<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA><REQUESTDESC>"
            f"<REPORTNAME>{report}</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{esc(company)}</SVCURRENTCOMPANY></STATICVARIABLES>"
            f"</REQUESTDESC><REQUESTDATA><TALLYMESSAGE xmlns:UDF=\"TallyUDF\">{body}</TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>")

def xml_credit_limit(job):
    p = job["params"]; lim = float(p["new_limit"])
    val = money(-abs(lim)) if lim else "0"            # a customer's credit limit is held as a debit (negative) amount
    body = (f'<LEDGER NAME="{esc(p["ledger"])}" ACTION="Alter"><NAME.LIST><NAME>{esc(p["ledger"])}</NAME></NAME.LIST>'
            f'<PARENT>{esc(p["parent"])}</PARENT><CREDITLIMIT>{val}</CREDITLIMIT></LEDGER>')
    return _env(job["tally_company"], "All Masters", body)

def xml_reversal(job):
    p = job["params"]; lines = ""
    for l in p["lines"]:
        a = float(l["amount"]); bills = ""
        for b in l.get("bills", []):
            bills += (f"<BILLALLOCATIONS.LIST><NAME>{esc(b['name'])}</NAME><BILLTYPE>{esc(b['type'])}</BILLTYPE>"
                      f"<AMOUNT>{money(b['amount'])}</AMOUNT></BILLALLOCATIONS.LIST>")
        lines += (f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{esc(l['ledger'])}</LEDGERNAME>"
                  f"<ISDEEMEDPOSITIVE>{'Yes' if a < 0 else 'No'}</ISDEEMEDPOSITIVE><AMOUNT>{money(a)}</AMOUNT>{bills}</ALLLEDGERENTRIES.LIST>")
    vt = p.get("voucher_type", "Journal")
    body = (f'<VOUCHER VCHTYPE="{esc(vt)}" ACTION="Create" OBJVIEW="Accounting Voucher View">'
            f"<DATE>{p['date'].replace('-', '')}</DATE><EFFECTIVEDATE>{p['date'].replace('-', '')}</EFFECTIVEDATE>"
            f"<VOUCHERTYPENAME>{esc(vt)}</VOUCHERTYPENAME><NARRATION>{esc(p['narration'])}</NARRATION>"
            f"<ISOPTIONAL>{'Yes' if p.get('optional') else 'No'}</ISOPTIONAL><ISINVOICE>No</ISINVOICE>{lines}</VOUCHER>")
    return _env(job["tally_company"], "Vouchers", body)

def guard_write(xml):
    """The write channel accepts exactly one LEDGER Alter (credit limit only) or one VOUCHER Create (Journal) per request."""
    u = xml.upper()
    if "<TALLYREQUEST>IMPORT DATA</TALLYREQUEST>" not in u: raise RuntimeError("blocked: not an import request")
    if any(x in u for x in ('ACTION="DELETE"', 'ACTION="CANCEL"', "<ISCANCELLED>YES", "<ISDELETED>YES")): raise RuntimeError("blocked: delete/cancel is never allowed")
    nl, nv = u.count("<LEDGER "), u.count("<VOUCHER ")
    if nl + nv != 1: raise RuntimeError("blocked: exactly one object per request")
    if nl and ('ACTION="ALTER"' not in u or re.search(r"<(OPENINGBALANCE|ADDRESS|EMAIL|LEDGERMOBILE|ISBILLWISEON|PARTYGSTIN)>", u)):
        raise RuntimeError("blocked: a ledger may only have its credit limit altered")
    if nv and 'ACTION="CREATE"' not in u: raise RuntimeError("blocked: vouchers can only be created")


# ------------------------------------------------------------------ talking to Tally (Windows agent)
def tally_cfg():
    import tally_connector as tc
    return tc, tc.settings()

def post_write(xml, c):
    guard_write(xml)
    url = f"http://{c['host']}:{c['port']}"
    req = urllib.request.Request(url, data=xml.encode("utf-8"), headers={"Content-Type": "text/xml;charset=utf-8"})
    with urllib.request.urlopen(req, timeout=90) as r:      # never resent: a resend could post twice
        return r.read().decode("utf-8", "ignore")

def parse_resp(txt):
    g = lambda t: (re.search(rf"<{t}>(.*?)</{t}>", txt, re.S | re.I) or [None, ""])[1].strip()
    errs = re.findall(r"<LINEERROR>(.*?)</LINEERROR>", txt, re.S | re.I)
    return {"created": g("CREATED"), "altered": g("ALTERED"), "errors": g("ERRORS"), "exceptions": g("EXCEPTIONS"),
            "lastvchid": g("LASTVCHID"), "line_errors": [e.strip() for e in errs][:5]}

LEDGER_FIELDS = ["NAME", "PARENT", "CREDITLIMIT", "OPENINGBALANCE", "BILLCREDITPERIOD", "ISBILLWISEON", "PARTYGSTIN", "EMAIL", "LEDGERMOBILE"]
def read_ledger(tc, c, company, name):
    xml = tc.collection_req("FALed", "Ledger", LEDGER_FIELDS, company=company, filt=f'$Name = "{name}"')
    raw, _ = tc.post(xml, c, timeout=60)
    rows = tc.parse_collection(tc.clean_xml(raw), "Ledger", LEDGER_FIELDS)
    rows = rows[0] if isinstance(rows, tuple) else rows
    for r in rows:
        if (r.get("NAME") or "").strip() == name: return {k: (r.get(k) or "").strip() for k in LEDGER_FIELDS}
    return None

def find_voucher(tc, c, company, date, tag):
    d = date.replace("-", "")
    raw, _ = tc.post(tc.daybook_req(company, d, d), c, timeout=90)
    V = tc.parse_vouchers(tc.clean_xml(raw), "x", ["DATE", "VOUCHERTYPENAME", "VOUCHERNUMBER", "NARRATION", "MASTERID", "ISOPTIONAL"])
    V = V[0] if isinstance(V, tuple) else V
    return [v for v in V if tag in (v.get("NARRATION") or "")]

def process(log=print):
    """Windows agent: post every pending job once, verify it in Tally, record the result."""
    files = sorted(glob.glob(os.path.join(PEND, "*.json")))
    if not files: return 0
    C = cfg(); posted = done_ids(); n = 0
    tc, c = tally_cfg()
    for fp in files:
        job = jread(fp, {}); jid = job.get("id"); res = {"id": jid, "event": "result", "at": _now(), "op": job.get("op"),
                                                         "company": job.get("company_id"), "finding_id": job.get("finding_id")}
        try:
            if not jid or job.get("op") not in OPS: raise RuntimeError("invalid job")
            if job["company_id"] not in C.get("enabled_companies", []) or job["op"] not in C.get("allowed_ops", []):
                raise RuntimeError("Tally writes are not enabled for this company / entry type (config/tally_write.json)")
            if jid in posted: res.update(status="Posted", detail="already posted earlier - not posted again"); raise StopIteration
            if job["op"] == "set_credit_limit":
                p = job["params"]; before = read_ledger(tc, c, job["tally_company"], p["ledger"])
                if not before: raise RuntimeError(f"ledger not found in Tally: {p['ledger']}")
                txt = post_write(xml_credit_limit(job), c); r = parse_resp(txt); res["tally_response"] = r
                if r["line_errors"] or (r["errors"] not in ("", "0")): raise RuntimeError("Tally refused: " + "; ".join(r["line_errors"] or [r["errors"]]))
                after = read_ledger(tc, c, job["tally_company"], p["ledger"]) or {}
                got = abs(float((after.get("CREDITLIMIT") or "0").replace(",", "") or 0))
                changed = [k for k in LEDGER_FIELDS if k != "CREDITLIMIT" and (before.get(k) or "") != (after.get(k) or "")]
                if abs(got - abs(float(p["new_limit"]))) > 0.5: raise RuntimeError(f"verification failed: Tally shows credit limit {got}, expected {p['new_limit']}")
                if changed: raise RuntimeError("verification failed: other ledger fields changed: " + ", ".join(changed))
                res.update(status="Posted", detail=f"Credit limit of {p['ledger']} changed from {before.get('CREDITLIMIT') or 'not set'} to {after.get('CREDITLIMIT')} in Tally (verified; no other field changed)",
                           before=before, after=after)
            else:
                p = job["params"]; tag = p["tag"]
                if find_voucher(tc, c, job["tally_company"], p["date"], tag):
                    res.update(status="Posted", detail="a voucher with this approval tag already exists in Tally - not posted again"); raise StopIteration
                txt = post_write(xml_reversal(job), c); r = parse_resp(txt); res["tally_response"] = r
                if r["line_errors"] or (r["errors"] not in ("", "0")) or r["created"] in ("", "0"):
                    raise RuntimeError("Tally refused: " + "; ".join(r["line_errors"] or [f"created={r['created']} errors={r['errors']}"]))
                found = find_voucher(tc, c, job["tally_company"], p["date"], tag)
                if not found: raise RuntimeError("verification failed: the posted voucher could not be read back")
                v = found[0]
                res.update(status="Posted", detail=f"{v.get('VOUCHERTYPENAME')} {v.get('VOUCHERNUMBER') or ''} dated {p['date']} posted in Tally"
                                                   f"{' as an Optional (memo) voucher' if p.get('optional') else ''}: reverses {p['original']} (verified)",
                           voucher={k: v.get(k) for k in ("VOUCHERTYPENAME", "VOUCHERNUMBER", "MASTERID", "ISOPTIONAL")})
        except StopIteration:
            pass
        except (urllib.error.URLError, socket.timeout, ConnectionError) as e:
            tries = job.get("tries", 0) + 1; job["tries"] = tries; jwrite(fp, job)
            if tries < 3: log(f"tally write {jid}: Tally not reachable ({e}) - will retry"); continue
            res.update(status="Failed", detail=f"Tally not reachable after {tries} tries: {e}")
        except Exception as e:
            res.update(status="Failed", detail=str(e)[:400])
        res["job"] = job; logline(res); jwrite(os.path.join(DONE, f"{jid}.json"), res)
        try: os.replace(fp, os.path.join(DONE, f"{jid}.job.json"))
        except OSError: pass
        log(f"tally write {jid} {job.get('op')} {res.get('status')}: {res.get('detail')}"); n += 1
    return n

# ------------------------------------------------------------------ Claude run side: build jobs from approvals (pandas allowed here)
def _ledgers(cid):
    import pandas as pd
    return pd.read_csv(os.path.join(ROOT, "companies", cid, "data", "masters", "ledgers.csv"), dtype=str).fillna("")

def _voucher(cid, vkey):
    import pandas as pd
    base = os.path.join(ROOT, "companies", cid, "data", "transactions")
    V = L = B = None
    for p in glob.glob(os.path.join(base, "*", "*", "vouchers.csv")):
        d = pd.read_csv(p, dtype=str).fillna(""); d = d[d["voucher_key"] == vkey]
        if len(d):
            V = d.iloc[0].to_dict(); folder = os.path.dirname(p)
            L = pd.read_csv(os.path.join(folder, "voucher_lines.csv"), dtype=str).fillna("")
            L = L[(L["voucher_key"] == vkey) & (L.get("is_active", "True") != "False")]
            bp = os.path.join(folder, "bill_allocations.csv")
            B = pd.read_csv(bp, dtype=str).fillna("") if os.path.exists(bp) else pd.DataFrame(columns=["voucher_key"])
            B = B[(B["voucher_key"] == vkey) & (B.get("is_active", "True") != "False")] if len(B) else B
            break
    return V, L, B

def tally_name(cid):
    import common
    return common.company_cfg(cid).get("tally_name") or cid

def build_job(cid, finding_id, op, params, approved_by, approved_at, test=False):
    C = cfg()
    if cid not in C.get("enabled_companies", []): raise ValueError(f"Tally writes are not enabled for {cid}")
    if op not in C.get("allowed_ops", []): raise ValueError(f"{op} is not an allowed Tally entry")
    if op == "set_credit_limit":
        led = _ledgers(cid); name = params["ledger"]; r = led[led["NAME"] == name]
        if r.empty: raise ValueError(f"ledger not found: {name}")
        lim = float(str(params["new_limit"]).replace(",", ""))
        if lim < 0 or lim > 1e10: raise ValueError("credit limit must be between 0 and 1,000 crore")
        p = {"ledger": name, "parent": r.iloc[0]["PARENT"], "new_limit": round(lim, 2), "old_limit": r.iloc[0].get("CREDITLIMIT", "")}
    else:
        if not test:     # a reversal changes the books: it needs a real vendor statement / bank record attached (config/evidence_types.yaml > required_evidence)
            import common
            pa = (common.read_json(common.cdir(cid, "actions", "prepared_actions.json"), {}).get("prepared", {}).get(finding_id) or {})
            ev = pa.get("evidence") or {}
            if ev.get("required") and not ev.get("required_ok"):
                raise ValueError("no real evidence attached yet (" + " or ".join(ev["required"]) + ") - add it as a data source in Settings, save, and approve again")
        vkey = params["voucher_key"]; V, L, B = _voucher(cid, vkey)
        if V is None or L is None or L.empty: raise ValueError("voucher not found in the stored Tally data")
        if V.get("ISCANCELLED") == "Yes": raise ValueError("that voucher is cancelled")
        names = set(_ledgers(cid)["NAME"])                 # one row per line: prefer the ledger name as it is in Tally now
        L = L.assign(_cur=L["ledger"].isin(names)).sort_values(["line_seq", "_cur", "extracted_at"]).drop_duplicates("line_seq", keep="last")
        if len(B): B = B.assign(_cur=B["ledger"].isin(names)).sort_values(["line_seq", "bill_seq", "_cur", "extracted_at"]).drop_duplicates(["line_seq", "bill_seq"], keep="last")
        if not L["ledger"].isin(names).all(): raise ValueError("a ledger in this voucher is not in the Tally ledger list: " + ", ".join(L[~L["ledger"].isin(names)]["ledger"]))
        amts = [float(x or 0) for x in L["amount"]]
        if abs(sum(amts)) > 0.5: raise ValueError("voucher does not balance - cannot reverse automatically")
        total = sum(a for a in amts if a < 0) * -1
        if total > float(C.get("max_amount", 100000)) and not params.get("allow_above_cap"):
            raise ValueError(f"amount ₹{total:,.0f} is above the write-back cap ₹{float(C.get('max_amount', 100000)):,.0f} (config/tally_write.json)")
        lines = []
        for _, l in L.sort_values("line_seq", key=lambda s: s.astype(int)).iterrows():
            bl = B[B["line_seq"] == l["line_seq"]] if len(B) else B
            bills = [{"name": b["bill_name"] or "", "type": ("Agst Ref" if b["bill_type"] == "New Ref" else (b["bill_type"] or "On Account")),
                      "amount": -float(b["amount"] or 0)} for _, b in bl.iterrows()] if len(bl) else []
            lines.append({"ledger": l["ledger"], "amount": -float(l["amount"] or 0), "bills": bills})
        date = params.get("date") or V["txn_date"]
        original = f"{V['VOUCHERTYPENAME']} {V['VOUCHERNUMBER']} dated {V['txn_date']} (₹{total:,.2f})"
        p = {"voucher_key": vkey, "original": original, "date": date, "voucher_type": C.get("reversal_voucher_type", "Journal"),
             "optional": bool(params.get("optional")), "lines": lines, "amount": round(total, 2)}
    jid = job_id(cid, finding_id, op, {k: v for k, v in p.items() if k not in ("old_limit", "lines")})
    if op == "reverse_voucher":
        p["tag"] = f"[FQ:{jid}]"
        p["narration"] = (("TEST - " if test else "") + f"Reversal of duplicate {p['original']}. FlowIQ Automation finding {finding_id}, "
                          f"approved in the FlowIQ Automation Action Hub{'' if str(approved_by).startswith('u_') else ' by ' + str(approved_by)} on {approved_at[:10]}. {p['tag']}")
    return {"id": jid, "company_id": cid, "tally_company": tally_name(cid), "finding_id": finding_id, "op": op, "params": p,
            "approved_by": approved_by, "approved_at": approved_at, "queued_at": _now(), "test": test}

def enqueue(job):
    if job["id"] in done_ids(): return "already posted"
    if os.path.exists(os.path.join(PEND, job["id"] + ".json")): return "already queued"
    jwrite(os.path.join(PEND, job["id"] + ".json"), job)
    logline({"id": job["id"], "event": "queued", "at": _now(), "op": job["op"], "company": job["company_id"], "finding_id": job["finding_id"],
             "approved_by": job["approved_by"], "params": {k: v for k, v in job["params"].items() if k != "lines"}})
    return "queued"

def queue(export_dir, cids):
    """From the exported Action Hub documents: every action approved for a Tally entry becomes one job."""
    folder = os.path.join(export_dir, "actions") if os.path.isdir(os.path.join(export_dir, "actions")) else export_dir
    out = []
    for fp in sorted(glob.glob(os.path.join(folder, "*.json"))):
        d = jread(fp, {}); d = d.get("data", d) if isinstance(d, dict) else {}
        tw = d.get("tally_write") or {}
        if d.get("status") != "Approved - posting to Tally" or not tw or (cids and d.get("company") not in cids): continue
        try:
            job = build_job(d["company"], d["finding_id"], tw.get("op"), tw.get("params") or {}, tw.get("approved_by") or d.get("approved_by", ""),
                            tw.get("approved_at") or _now())
            out.append({"finding_id": d["finding_id"], "company": d["company"], "id": job["id"], "result": enqueue(job)})
        except Exception as e:
            out.append({"finding_id": d.get("finding_id"), "company": d.get("company"), "id": "", "result": "rejected: " + str(e)})
    return out

def results():
    rep = set(jread(REPORTED, {"ids": []}).get("ids", []))
    return [r for r in (jread(p, {}) for p in sorted(glob.glob(os.path.join(DONE, "*.json"))) if not p.endswith(".job.json"))
            if r.get("id") and r["id"] not in rep]

def ack(jid):
    r = jread(REPORTED, {"ids": []}); r.setdefault("ids", []).append(jid); jwrite(REPORTED, r)


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: print(__doc__); sys.exit(0)
    if a[0] == "queue":
        cids = a[a.index("--companies") + 1].split(",") if "--companies" in a else None
        print(json.dumps(queue(a[1], cids), indent=1, ensure_ascii=False))
    elif a[0] == "results":
        print(json.dumps([{k: r.get(k) for k in ("id", "company", "finding_id", "op", "status", "detail", "at")} for r in results()], indent=1, ensure_ascii=False))
    elif a[0] == "ack":
        ack(a[1]); print("acknowledged", a[1])
    elif a[0] == "test-credit-limit":
        j = build_job(a[1], "TEST-credit-limit", "set_credit_limit", {"ledger": a[2], "new_limit": a[3]}, "owner (chat test)", _now(), test=True)
        print(j["id"], enqueue(j)); print(xml_credit_limit(j))
    elif a[0] == "test-reversal":
        j = build_job(a[1], "TEST-reversal", "reverse_voucher", {"voucher_key": a[2], "optional": len(a) > 3 and a[3] == "optional", "date": a[4] if len(a) > 4 else None}, "owner (chat test)", _now(), test=True)
        print(j["id"], enqueue(j)); print(xml_reversal(j))
    elif a[0] == "process":
        print("processed", process())
    else: print(__doc__); sys.exit(2)
