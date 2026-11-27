"""whatsapp_send.py - overdue-payment reminders on WhatsApp through SmartPing (approved Utility template), FlowIQ Automation.

Two halves:
  queue   (run by Claude, only after the owner asks in chat or approves in the Action Hub)
          python scripts/whatsapp_send.py queue <company_id> [--findings F-1,F-2 | --all] [--top N] [--force]
          Builds one reminder per open UC1 (overdue receivables) finding from the latest bill-wise receivables, and writes it
          to inbox/whatsapp_outbox/. Live by default: each reminder goes to the customer's own mobile (contact sheet or Tally).
          Only if the owner sets send_mode "owner_only" do reminders go to config/whatsapp.json test_recipients (the owner's numbers).
  process (run by the Windows agent every 5 minutes; standard library only)
          Sends every queued message through the SmartPing campaign API, re-checks the send lock at send time,
          and records the result in companies/<id>/actions/whatsapp_log.csv and logs/whatsapp_log.jsonl.
  results python scripts/whatsapp_send.py results [company_id]      last results
  preview python scripts/whatsapp_send.py preview <company_id> [...]  what queue would send, nothing written

Providers (config/whatsapp.json "provider"; see docs/WHATSAPP_SETUP.md):
  smartping   campaign API (also AiSensy-style panels): POST api.url {apiKey, campaignName, destination, userName, templateParams}
  meta_cloud  WhatsApp Cloud API direct from Meta: POST graph.facebook.com/<version>/<phone_number_id>/messages, Bearer token
  generic     any other provider: api.url + api.headers + api.body_template with {{key}} {{destination}} {{template}} {{language}}
              {{params_json}} {{user_name}} placeholders
The API key is never stored in FlowIQ Automation: the agent reads it from %USERPROFILE%\\.flowiq_automation\\smartping_key.txt.
Template (config/whatsapp.json templates.payment_reminder), parameters in order:
  {{1}} customer  {{2}} our company  {{3}} overdue amount  {{4}} bill number(s)  {{5}} earliest due date  {{6}} days overdue
"""
import csv, datetime as dt, glob, json, os, re, shutil, sys, urllib.request, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
CFG = os.path.join(ROOT, "config", "whatsapp.json")
OUTBOX = os.path.join(ROOT, "inbox", "whatsapp_outbox"); SENT = os.path.join(ROOT, "inbox", "whatsapp_sent")
GLOBAL_LOG = os.path.join(ROOT, "logs", "whatsapp_log.jsonl")
KEY_DIR = os.path.join(os.path.expanduser("~"), ".flowiq_automation")
def key_file(c=None):
    """smartping -> smartping_key.txt, meta_cloud -> whatsapp_token.txt, generic -> whatsapp_key.txt (all in %USERPROFILE%\\.flowiq_automation).
    A key saved under the package's previous name is still found (INSTALL_AGENT.bat also copies it across)."""
    prov = (c or {}).get("provider", "smartping")
    name = {"smartping": "smartping_key.txt", "meta_cloud": "whatsapp_token.txt"}.get(prov, "whatsapp_key.txt")
    p = os.path.join(KEY_DIR, name); old = os.path.join(os.path.expanduser("~"), "." + "fin" + "automation", name)
    return old if not os.path.exists(p) and os.path.exists(old) else p
KEY_FILE = key_file()
LOG_COLS = ["at", "company", "finding_id", "party", "to", "mode", "template", "params", "status", "detail", "queued_at", "queued_by"]

def now(): return dt.datetime.now().astimezone().isoformat(timespec="seconds")   # with the UTC offset, so the dashboard can order it
def cfg():
    with open(CFG, encoding="utf-8") as f: return json.load(f)

def inr(x):
    v = int(round(float(x or 0))); s = str(abs(v))
    if len(s) > 3: s = re.sub(r"\B(?=(\d{2})+(?!\d))", ",", s[:-3]) + "," + s[-3:]
    return ("-" if v < 0 else "") + s

def dmy(iso):
    try: return dt.date.fromisoformat(str(iso)[:10]).strftime("%d-%b-%Y")
    except Exception: return ""

def clean(s, n=200):
    """WhatsApp template values: no newlines / tabs / runs of spaces; kept short."""
    s = re.sub(r"[\r\n\t]+", " ", str(s or "")); s = re.sub(r" {2,}", " ", s).strip()
    return s[:n]

def digits10(num):
    d = re.sub(r"\D", "", str(num or ""))
    if len(d) == 12 and d.startswith("91"): d = d[2:]
    if len(d) == 11 and d.startswith("0"): d = d[1:]
    return d if len(d) == 10 else ""

def dest(num, c):
    d = digits10(num)
    if not d: return ""
    return ("91" + d) if c.get("api", {}).get("destination_format") == "91XXXXXXXXXX" else d

def read_csv(p):
    if not os.path.exists(p): return []
    with open(p, encoding="utf-8", newline="") as f: return list(csv.DictReader(f))

def append_log(cid, row):
    os.makedirs(os.path.dirname(GLOBAL_LOG), exist_ok=True)
    with open(GLOBAL_LOG, "a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")
    p = os.path.join(ROOT, "companies", cid, "actions", "whatsapp_log.csv"); new = not os.path.exists(p)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LOG_COLS, extrasaction="ignore")
        if new: w.writeheader()
        w.writerow({**row, "params": " | ".join(row.get("params") or []), "to": ", ".join(row.get("to") or [])})

# ------------------------------------------------------------------ queue (Claude side)
def company_name(cid):
    try:
        sys.path.insert(0, HERE); import common
        return common.company_alias(cid) or cid
    except Exception: return cid

def reminders(cid, only=None, top=None):
    """One reminder per open UC1 finding: values from the latest bill-wise receivables snapshot, else from the finding."""
    pf = os.path.join(ROOT, "companies", cid, "actions", "prepared_actions.json")
    prepd = (json.load(open(pf, encoding="utf-8")).get("prepared") or {}) if os.path.exists(pf) else {}
    # reviewed and kept by Claude, and the action is a customer reminder (not a dispute routed to sales or a receipt to book)
    kept = {k for k, v in prepd.items() if ((v or {}).get("action") or {}).get("type") == "reminder"}
    F = [r for r in read_csv(os.path.join(ROOT, "companies", cid, "findings", "findings_latest.csv")) if r.get("use_case") == "UC1" and r.get("finding_id") in kept]
    if only: F = [r for r in F if r["finding_id"] in only]
    snaps = sorted(glob.glob(os.path.join(ROOT, "companies", cid, "data", "balances", "*", "bills_receivable.csv")))
    B = read_csv(snaps[-1]) if snaps else []
    out = []
    for f in sorted(F, key=lambda r: -float(r.get("amount_at_stake") or 0)):
        party = f.get("party", "")
        od = [b for b in B if b.get("party") == party and int(float(b.get("overdue_days") or 0)) > 0 and float(b.get("outstanding") or 0) > 0.5]
        if od:
            od.sort(key=lambda b: b.get("due_date") or "")
            amount = sum(float(b["outstanding"]) for b in od)
            if float(f.get("amount_at_stake") or 0) > 0:          # never ask for more than the ledger owes: UC1 caps bill-wise
                amount = min(amount, float(f["amount_at_stake"]))  # overdue at the ledger balance (receipts posted On Account)
            refs = [b["bill_ref"] for b in od if b.get("bill_ref")]
            bills = ", ".join(refs[:3]) + (f" +{len(refs) - 3} more" if len(refs) > 3 else "")
            due = dmy(od[0].get("due_date")); days = max(int(float(b.get("overdue_days") or 0)) for b in od)
        else:                                     # running account kept without bills (e.g. member dues pooled in one ledger):
            out.append({"finding_id": f["finding_id"], "party": party, "skip": "running account without overdue bills - no reminder"}); continue
        out.append({"finding_id": f["finding_id"], "party": party, "amount": amount,
                    "params": [clean(party, 60), clean(company_name(cid), 60), inr(amount), clean(bills, 120), due or "as per our statement", str(days)]})
    return out[:top] if top else out

def sent_recently(cid, fid, days=3):
    cut = (dt.datetime.now() - dt.timedelta(days=days)).isoformat()
    return any(r.get("finding_id") == fid and r.get("status") == "Sent" and r.get("at", "") >= cut
               for r in read_csv(os.path.join(ROOT, "companies", cid, "actions", "whatsapp_log.csv")))

def contact_mobile(cid, party):
    """Real customer number (only used in live mode): this company's WhatsApp contact list, then its contact sheet, then Tally's
    ledger mobile. Columns: party, mobile (+ optional contact_person, source)."""
    for p in (os.path.join(ROOT, "config", "companies", cid, "whatsapp_contacts.csv"),   # WhatsApp numbers per customer (this company only)
              os.path.join(ROOT, "config", "companies", cid, "contacts_master.csv")):
        for r in read_csv(p):
            if (r.get("party") or r.get("name") or "").strip().lower() == party.strip().lower():
                m = r.get("mobile") or r.get("phone") or r.get("whatsapp")
                if digits10(m): return m
    for r in read_csv(os.path.join(ROOT, "companies", cid, "data", "masters", "ledgers.csv")):
        if r.get("NAME") == party and digits10(r.get("LEDGERMOBILE")): return r["LEDGERMOBILE"]
    return ""

def is_live(c, cid):
    """Live unless the owner restricts it: send_mode "test"/"owner_only" = owner's numbers only; live_companies empty = every company."""
    return c.get("send_mode", "live") not in ("test", "owner_only") and (not c.get("live_companies") or cid in c.get("live_companies"))

def queue(cid, only=None, top=None, force=False, by="owner (chat)"):
    c = cfg(); t = c["templates"]["payment_reminder"]
    if not t.get("name"): raise SystemExit("No approved template set in config/whatsapp.json")
    live = is_live(c, cid)
    os.makedirs(OUTBOX, exist_ok=True); res = []
    for r in reminders(cid, only, top):
        if r.get("skip"): res.append(f"skipped {r['party']}: {r['skip']}"); continue
        if not force and sent_recently(cid, r["finding_id"]):
            res.append(f"skipped {r['party']}: already sent in the last 3 days"); continue
        params = list(r["params"])
        if live:
            to = [contact_mobile(cid, r["party"])]
            if not digits10(to[0]): res.append(f"needs a mobile: {r['party']} (add it to the contact sheet or Tally)"); continue
        else:                                     # owner-only mode: never a customer. If this customer is mapped to one of the owner's numbers
            tests = list(c.get("test_recipients") or [])          # (whatsapp_contacts.csv), only that number gets it; else all of them
            m = contact_mobile(cid, r["party"])
            to = [t for t in tests if digits10(t) == digits10(m)] or tests
        job = {"id": f"{cid}__{r['finding_id']}__{dt.datetime.now():%Y%m%d%H%M%S}", "company": cid, "finding_id": r["finding_id"],
               "party": r["party"], "to": to, "mode": "live" if live else "test", "template": t["name"], "params": params,
               "queued_at": now(), "queued_by": by}
        with open(os.path.join(OUTBOX, job["id"] + ".json"), "w", encoding="utf-8") as f: json.dump(job, f, ensure_ascii=False, indent=1)
        append_log(cid, {**job, "at": now(), "status": "Queued", "detail": "waiting for the Windows agent (within 5 minutes)"})
        res.append(f"queued {r['party']}: ₹{params[2]}, bills {params[3]}, due {params[4]}, {params[5]} days -> {', '.join(to)} ({job['mode']})")
    return res

# ------------------------------------------------------------------ process (Windows agent side, stdlib only)
def _post(url, body, timeout=30, headers=None):
    h = {"Content-Type": "application/json"}; h.update(headers or {})
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r: return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e: return e.code, e.read().decode("utf-8", "replace")

def build_request(c, key, num, job):
    """(url, body, headers) for one message, per provider."""
    api = c.get("api") or {}; prov = c.get("provider", "smartping"); t = (c.get("templates") or {}).get("payment_reminder") or {}
    if prov == "meta_cloud":
        url = f"https://graph.facebook.com/{api.get('version', 'v20.0')}/{api['phone_number_id']}/messages"
        body = {"messaging_product": "whatsapp", "to": "91" + digits10(num), "type": "template",
                "template": {"name": job.get("template") or t.get("name"), "language": {"code": t.get("language_code") or t.get("language") or "en"},
                             "components": [{"type": "body", "parameters": [{"type": "text", "text": p} for p in job["params"]]}]}}
        return url, body, {"Authorization": "Bearer " + key}
    if prov == "generic":
        rep_ = {"{{key}}": key, "{{destination}}": dest(num, c), "{{template}}": job.get("template") or t.get("name", ""),
                "{{language}}": t.get("language", "en"), "{{user_name}}": job["params"][0]}
        txt = json.dumps(api.get("body_template") or {})
        for k, v in rep_.items(): txt = txt.replace(k, json.dumps(v)[1:-1])
        txt = txt.replace('"{{params_json}}"', json.dumps(job["params"]))
        hdr = {k: v.replace("{{key}}", key) for k, v in (api.get("headers") or {}).items()}
        return api["url"], json.loads(txt), hdr
    body = {"apiKey": key, "campaignName": api.get("campaign_name", ""), "destination": dest(num, c),
            "userName": job["params"][0], "templateParams": job["params"], "source": api.get("source", "FlowIQ_Automation"),
            "media": {}, "buttons": [], "carouselCards": [], "location": {}, "attributes": {}, "paramsFallbackValue": {}}
    return api["url"], body, {}

def accepted(code, txt):
    t = txt.lower()
    return 200 <= code < 300 and '"error' not in t and '"success":"false"' not in t.replace(" ", "") and '"success":false' not in t.replace(" ", "")

AGENT_STATUS = os.path.join(ROOT, "logs", "whatsapp_agent_status.json")
def agent_status():
    """Written by the Windows agent each run: is the key file there? (the file name only, never the key). Shown in Settings."""
    try: c = cfg()
    except Exception: return
    kf = key_file(c)
    try: has = bool(open(kf, encoding="utf-8").read().strip())
    except OSError: has = False
    st = {"checked_at": now(), "provider": c.get("provider"), "key_file": os.path.basename(kf), "key_saved": has}
    try:
        old = json.load(open(AGENT_STATUS, encoding="utf-8")) if os.path.exists(AGENT_STATUS) else {}
        if {k: old.get(k) for k in ("provider", "key_file", "key_saved")} != {k: st[k] for k in ("provider", "key_file", "key_saved")} or old.get("checked_at", "")[:10] != st["checked_at"][:10]:
            os.makedirs(os.path.dirname(AGENT_STATUS), exist_ok=True); json.dump(st, open(AGENT_STATUS, "w", encoding="utf-8"), indent=1)
    except Exception: pass

def mask(n):
    d = re.sub(r"\D", "", str(n)); return ("+" + d[:-10] + " " if len(d) > 10 else "") + "••••••" + d[-4:] if len(d) >= 8 else "?"

def setup_info():
    """WhatsApp setup state for Settings > WhatsApp (works before anything is set up). Never includes a key."""
    try: c = cfg()
    except Exception: return {"state": "not_set_up", "missing": ["config/whatsapp.json"]}
    prov = c.get("provider") or "smartping"; api = c.get("api") or {}; t = (c.get("templates") or {}).get("payment_reminder") or {}
    ag = {}
    try: ag = json.load(open(AGENT_STATUS, encoding="utf-8"))
    except Exception: pass
    miss = []
    if not t.get("name"): miss.append("approved template name")
    if prov == "meta_cloud":
        if not api.get("phone_number_id"): miss.append("Meta phone number ID")
    elif not api.get("url"): miss.append("provider API URL")
    if prov == "smartping" and not api.get("campaign_name"): miss.append("API campaign name")
    if c.get("send_mode", "live") in ("test", "owner_only") and not c.get("test_recipients"): miss.append("the owner's numbers")
    key = ag.get("key_saved") if ag.get("provider") == prov else None
    if key is False: miss.append(f"API key file on the PC ({os.path.basename(key_file(c))})")
    started = bool(t.get("name") or api.get("url") or api.get("phone_number_id"))
    state = "not_set_up" if not started else ("incomplete" if miss else ("off" if not c.get("enabled") else "ready"))
    return {"state": state, "provider": prov, "enabled": bool(c.get("enabled")), "template": t.get("name") or "", "language": t.get("language") or "en",
            "text": t.get("text") or "", "test_numbers": [mask(x) for x in c.get("test_recipients") or []], "test_count": len(c.get("test_recipients") or []),
            "api_url": api.get("url", "") if prov != "meta_cloud" else "", "campaign_name": api.get("campaign_name", ""),
            "phone_number_id": api.get("phone_number_id", ""), "destination_format": api.get("destination_format", "10digit"),
            "mode": "test" if c.get("send_mode", "live") in ("test", "owner_only") else "live", "live_companies": list(c.get("live_companies") or []), "key_saved": key,
            "key_file": os.path.basename(key_file(c)), "agent_checked_at": ag.get("checked_at", ""), "missing": miss,
            "applied_at": c.get("_applied_from_dashboard", {}).get("at", "")}

# ---- settings saved in the dashboard (store doc settings/_whatsapp), applied on the PC by settings_sync.py
TPL_RX = re.compile(r"^[a-z0-9_]{1,512}$")
def _secretish(v):
    """True if a value looks like a real key/token (long unbroken string) rather than a placeholder."""
    return isinstance(v, str) and "{{" not in v and bool(re.search(r"[A-Za-z0-9_\-\.=+/]{32,}", v))
def apply_dashboard(doc, log=print):
    """Merge Settings > WhatsApp into config/whatsapp.json. Only setup fields; never send_mode, live_companies or any key.
    Returns (changed_fields, problems). Nothing is written if there is a problem."""
    w = (doc or {}).get("whatsapp") if isinstance(doc, dict) else None
    if not isinstance(w, dict): return [], []
    probs = []; c = cfg() if os.path.exists(CFG) else {}
    new = json.loads(json.dumps(c))
    prov = w.get("provider", c.get("provider", "smartping"))
    if prov not in ("smartping", "meta_cloud", "generic"): probs.append(f"unknown provider '{prov}'")
    new["provider"] = prov
    if "enabled" in w: new["enabled"] = bool(w["enabled"])
    if "test_recipients" in w:
        nums = []
        for x in w.get("test_recipients") or []:
            d = re.sub(r"\D", "", str(x))
            if len(d) == 10: nums.append("+91" + d)
            elif 11 <= len(d) <= 15: nums.append("+" + d)
            elif d: probs.append(f"owner's number '{x}' is not a valid mobile number")
        new["test_recipients"] = sorted(set(nums), key=nums.index)
    t = w.get("template") or {}
    T = new.setdefault("templates", {}).setdefault("payment_reminder", {})
    if "name" in t:
        n = str(t.get("name") or "").strip()
        if n and not TPL_RX.match(n): probs.append("template name may use only lowercase letters, digits and _")
        T["name"] = n
    if "language" in t:
        l = str(t.get("language") or "en").strip()
        if not re.fullmatch(r"[a-z]{2,3}(_[A-Z]{2})?", l): probs.append(f"template language '{l}' should look like en or en_US")
        T["language"] = l; T.pop("language_code", None)
    if "text" in t:
        tx = str(t.get("text") or "").strip()
        if tx and sorted(set(re.findall(r"\{\{(\d+)\}\}", tx))) != [str(i) for i in range(1, 7)]:
            probs.append("template text must use exactly the six values {{1}}..{{6}} (customer, company, amount, bills, due date, days)")
        T["text"] = tx
    a = w.get("api") or {}
    A = {}
    if "api" not in w and prov == c.get("provider"):              # a partial save (e.g. only switching sending on/off) keeps the API settings
        A = dict(c.get("api") or {})
    elif prov == "smartping":
        A = {"url": str(a.get("url") or "").strip(), "campaign_name": str(a.get("campaign_name") or "").strip(),
             "source": str(a.get("source") or "FlowIQ_Automation").strip(), "destination_format": a.get("destination_format") or "10digit"}
    elif prov == "meta_cloud":
        A = {"phone_number_id": re.sub(r"\D", "", str(a.get("phone_number_id") or "")), "version": str(a.get("version") or "v20.0").strip()}
        if a.get("version") and not re.fullmatch(r"v\d+\.\d+", A["version"]): probs.append("Meta API version should look like v20.0")
    else:
        A = {"url": str(a.get("url") or "").strip(), "headers": a.get("headers") or {}, "body_template": a.get("body_template") or {},
             "destination_format": a.get("destination_format") or "10digit"}
        if not isinstance(A["headers"], dict) or not isinstance(A["body_template"], (dict, list)): probs.append("headers / body must be JSON objects")
    if A.get("url") and not str(A["url"]).startswith("https://"): probs.append("the API URL must start with https://")
    if prov != "meta_cloud" and A.get("destination_format") not in ("10digit", "91XXXXXXXXXX"): probs.append("destination format must be 10digit or 91XXXXXXXXXX")
    flat = []
    def walk(v):
        if isinstance(v, dict): [walk(x) for x in v.values()]
        elif isinstance(v, list): [walk(x) for x in v]
        else: flat.append(v)
    if "api" in w: walk({k: v for k, v in A.items() if k != "url"}); walk(re.sub(r"^[^?]*\??", "", A.get("url", "")))
    if any(_secretish(v) for v in flat): probs.append("a value looks like an API key or token - keys are never saved in settings; put the key in the file on the PC and use {{key}} in its place")
    old_api = c.get("api") or {}
    new["api"] = A if "api" not in w else {**({k: v for k, v in old_api.items() if k in ("source",)} if prov == c.get("provider") else {}), **A}
    if probs: return [], probs
    changed = [k for k in ("provider", "enabled", "test_recipients", "api") if c.get(k) != new.get(k)]
    if (c.get("templates") or {}).get("payment_reminder") != T: changed.append("template")
    if not changed: return [], []
    hist = os.path.join(ROOT, "config", "whatsapp_history"); os.makedirs(hist, exist_ok=True)
    if os.path.exists(CFG): shutil.copy2(CFG, os.path.join(hist, "whatsapp_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S") + ".json"))
    new["_applied_from_dashboard"] = {"at": now(), "saved_at": doc.get("saved_at", ""), "by": doc.get("by", ""), "fields": changed}
    with open(CFG, "w", encoding="utf-8") as f: json.dump(new, f, indent=1, ensure_ascii=False)
    with open(GLOBAL_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": now(), "company": "", "status": "Settings applied", "detail": "changed: " + ", ".join(changed), "queued_by": doc.get("by", "")}, ensure_ascii=False) + "\n")
    return changed, []

def process(log=print):
    agent_status()
    jobs = sorted(glob.glob(os.path.join(OUTBOX, "*.json")))
    if not jobs: return
    c = cfg(); api = c.get("api") or {}
    if not c.get("enabled"): log(f"whatsapp: {len(jobs)} queued, sending is switched off in config/whatsapp.json"); return
    kf = key_file(c)
    try: key = open(kf, encoding="utf-8").read().strip()
    except OSError: key = ""
    if not key: log(f"whatsapp: {len(jobs)} queued, no API key in {kf}"); return
    os.makedirs(SENT, exist_ok=True)
    for p in jobs:
        try: job = json.load(open(p, encoding="utf-8"))
        except Exception as e: log(f"whatsapp: unreadable job {p}: {e}"); continue
        cid = job.get("company", "")
        live_ok = is_live(c, cid)
        tests = {digits10(x) for x in c.get("test_recipients") or []}
        if job.get("mode") == "live" and not live_ok: status, detail = "Blocked", "company is not live for WhatsApp"
        elif job.get("mode") != "live" and any(digits10(x) not in tests for x in job.get("to") or []): status, detail = "Blocked", "owner-only mode: a number is not one of the owner's numbers"
        else:
            out = []
            for num in job.get("to") or []:
                try:
                    url, body, hdr = build_request(c, key, num, job); code, txt = _post(url, body, headers=hdr)
                except Exception as e: code, txt = 0, str(e)
                ok = accepted(code, txt)
                out.append((num, ok, f"HTTP {code}: {txt[:200]}"))
            status = "Sent" if all(o[1] for o in out) else ("Partly sent" if any(o[1] for o in out) else "Failed")
            detail = "; ".join(f"{n} {d}" for n, _, d in out)
        row = {**job, "at": now(), "status": status, "detail": detail}
        append_log(cid, row); log(f"whatsapp {job.get('finding_id')} {job.get('party')}: {status} ({detail[:160]})")
        os.replace(p, os.path.join(SENT, os.path.basename(p)))

def dashboard_info(cid):
    """What the Action Hub shows: the template text, each overdue reminder's values and who it would go to, last status."""
    try: c = cfg()
    except Exception: return {"configured": False, "setup": setup_info()}
    t = (c.get("templates") or {}).get("payment_reminder") or {}
    if not t.get("name"): return {"configured": False, "setup": setup_info()}
    live = is_live(c, cid)
    rem = {}
    for r in reminders(cid):
        if r.get("skip"): rem[r["finding_id"]] = {"skip": r["skip"]}; continue
        m = contact_mobile(cid, r["party"]); tests = list(c.get("test_recipients") or [])
        to = [m] if live else ([x for x in tests if digits10(x) == digits10(m)] or tests)
        params = list(r["params"])
        rem[r["finding_id"]] = {"params": params, "to": [x for x in to if x], "needs_mobile": live and not digits10(m)}
    last = {}
    for row in read_csv(os.path.join(ROOT, "companies", cid, "actions", "whatsapp_log.csv")):
        last[row.get("finding_id")] = {k: row.get(k) for k in ("at", "status", "detail", "to", "queued_by")}
    return {"configured": True, "enabled": bool(c.get("enabled")), "provider": c.get("provider"), "mode": "live" if live else "test",
            "template": t.get("name"), "text": t.get("text") or "", "reminders": rem, "last": last, "setup": setup_info()}

def results(cid=None, n=20):
    rows = []
    if os.path.exists(GLOBAL_LOG):
        rows = [json.loads(l) for l in open(GLOBAL_LOG, encoding="utf-8") if l.strip()]
    rows = [r for r in rows if not cid or r.get("company") == cid]
    for r in rows[-n:]: print(r["at"], r.get("company", "")[:14], r.get("party", "")[:30], r.get("status"), "|", str(r.get("detail", ""))[:150])

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: print(__doc__); sys.exit(2)
    opt = lambda k: a[a.index(k) + 1] if k in a else None
    only = set(opt("--findings").split(",")) if opt("--findings") else None
    top = int(opt("--top")) if opt("--top") else None
    if a[0] == "queue": print("\n".join(queue(a[1], only, top, "--force" in a, opt("--by") or "owner (chat)")) or "nothing to queue")
    elif a[0] == "preview":
        for r in reminders(a[1], only, top): print(r["finding_id"], "|", r.get("skip") and f"{r['party']}: SKIP ({r['skip']})" or " | ".join(r["params"]))
    elif a[0] == "process": process()
    elif a[0] == "results": results(a[1] if len(a) > 1 else None)
    else: print(__doc__); sys.exit(2)
