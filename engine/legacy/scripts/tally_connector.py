#!/usr/bin/env python3
"""
tally_connector.py - purpose-built, READ-ONLY TallyPrime connector (standard library only).

Runs on the computer where TallyPrime is open, inside the background Tally agent (agent.py).
Talks XML-over-HTTP to Tally (default http://localhost:9000), saves the raw response FIRST,
then parses it into flat CSVs that the rest of FlowIQ Automation picks up.

Commands (plain-English output):
  python tally_connector.py doctor                 -> checks port, HTTP, companies, every dataset
  python tally_connector.py companies              -> lists open companies
  python tally_connector.py fetch --company "X" --from 20240401 --to 20250331 [--datasets ledgers vouchers]
  python tally_connector.py fetch-all [--from YYYYMMDD] [--to YYYYMMDD]   -> every dataset, every company
  python tally_connector.py selftest               -> doctor + small fetch + tie-out
  python tally_connector.py ingest-inbox           -> fallback: ingest Tally XML exports dropped in inbox/<Company>/
Never writes to Tally: only Export requests are allowed (see _guard).
"""
import argparse, csv, datetime as dt, hashlib, html, json, os, re, socket, sys, time, uuid
import urllib.request, urllib.error
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(ROOT, "config")

# ---------------------------------------------------------------- tiny YAML reader (no installs on the Tally PC)
def load_yaml(path):
    try:
        import yaml  # use PyYAML if present
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    except ImportError:
        pass
    root, stack = {}, [(-1, None, None)]
    stack = [(-1, root)]
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()
    for raw in lines:
        line = raw.split(" #")[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        ind = len(line) - len(line.lstrip())
        s = line.strip()
        while stack and stack[-1][0] >= ind:
            stack.pop()
        parent = stack[-1][1]
        if s.startswith("- "):
            if isinstance(parent, list):
                parent.append(_scalar(s[2:]))
            continue
        k, _, v = s.partition(":")
        k, v = k.strip(), v.strip()
        if v == "":
            # look ahead decides list or dict; default dict, converted lazily
            child = {}
            parent[k] = child
            stack.append((ind, child))
            nxt = _next_nonblank(lines, raw)
            if nxt is not None and nxt.strip().startswith("- "):
                child = []
                parent[k] = child
                stack[-1] = (ind, child)
        else:
            parent[k] = _scalar(v)
    return root

def _next_nonblank(lines, cur):
    i = lines.index(cur)
    for l in lines[i + 1:]:
        if l.strip() and not l.lstrip().startswith("#"):
            return l
    return None

def _scalar(v):
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        return [_scalar(x) for x in v[1:-1].split(",") if x.strip()]
    if (v[:1] in "'\"") and v[-1:] == v[:1]:
        return v[1:-1]
    if v.lower() in ("true", "yes"): return True
    if v.lower() in ("false", "no"): return False
    try:
        return int(v)
    except ValueError:
        try: return float(v)
        except ValueError: return v

def settings():
    p = os.path.join(CFG, "settings.yaml")
    s = load_yaml(p) if os.path.exists(p) else {}
    t = (s or {}).get("tally", {}) or {}
    return {"host": os.environ.get("TALLY_HOST", t.get("host", "localhost")),
            "port": int(os.environ.get("TALLY_PORT", t.get("port", 9000))),
            "timeout": int(t.get("timeout_seconds", 120)),
            "retries": int(t.get("retries", 3)),
            "pause": float(t.get("pause_between_calls_seconds", 0.5)),
            "default_from": str(t.get("default_from", "")), "all": s,
            # windowed voucher fetch (large companies): per-request targets, a window that takes longer than
            # window_timeout is split in half after Tally has finished the first request
            "window_timeout": int(t.get("window_timeout_seconds", 600)),
            "window_max_vouchers": int(t.get("window_max_vouchers", 20000)),
            "window_max_bytes": int(t.get("window_max_mb", 40)) * 1_000_000,
            "busy_wait": int(t.get("busy_wait_seconds", 900)),
            # daily / on-demand syncs: changes_only = ask Tally only for vouchers created or edited since the last stored
            # AlterID (plus a light list of every voucher to catch deletions); full_history = the old way (whole history daily)
            "incremental": str(t.get("incremental_mode", "changes_only")),
            "deletion_check": str(t.get("deletion_check", "daily"))}

# ---------------------------------------------------------------- HTTP + XML helpers
CTRL = re.compile(r"&#(x[0-9a-fA-F]+|[0-9]+);")
RAWCTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

def clean_xml(data: bytes) -> str:
    """Decode Tally output (UTF-8 / UTF-16, with or without BOM) and drop invalid control characters."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        txt = data.decode("utf-16")
    elif len(data) > 3 and data[1:2] == b"\x00":
        txt = data.decode("utf-16-le", errors="replace")
    else:
        try: txt = data.decode("utf-8")
        except UnicodeDecodeError: txt = data.decode("latin-1")
    def fix(m):
        g = m.group(1)
        n = int(g[1:], 16) if g.startswith("x") else int(g)
        return "" if (n < 32 and n not in (9, 10, 13)) else m.group(0)
    txt = CTRL.sub(fix, txt)
    txt = re.sub(r"<(/?)[A-Za-z]+:([A-Za-z_])", r"<\1\2", txt)        # <UDF:X> -> <X>
    txt = re.sub(r'\sxmlns:[A-Za-z]+="[^"]*"', "", txt)
    return RAWCTRL.sub("", txt)

def esc(s): return html.escape(str(s), quote=True)

def _fld(name, expr, tag):
    return f'<FIELD NAME="{name}"><SET>{esc(expr)}</SET><XMLTAG>{tag}</XMLTAG></FIELD>'

AMT = "if $$IsDebit:$Amount then -$$NumValue:$Amount else $$NumValue:$Amount"
VCH_FIELDS = [("FV1", "$Guid", "V_GUID"), ("FV2", "$MasterId", "V_MASTERID"), ("FV3", "$AlterId", "V_ALTERID"),
              ("FV4", "$Date", "V_DATE"), ("FV5", "$VoucherTypeName", "V_TYPE"),
              ("FV6", "$Parent:VoucherType:$VoucherTypeName", "V_BASETYPE"), ("FV7", "$VoucherNumber", "V_NO"),
              ("FV8", "$Reference", "V_REF"), ("FV9", "$ReferenceDate", "V_REFDATE"), ("FV10", "$PartyLedgerName", "V_PARTY"),
              ("FV11", "$Narration", "V_NARR"), ("FV12", "$$String:$IsCancelled", "V_CANCELLED"),
              ("FV13", "$$String:$IsOptional", "V_OPTIONAL"), ("FV14", "$$String:$IsInvoice", "V_INVOICE"),
              ("FV15", "$PartyGSTIN", "V_GSTIN"), ("FV16", "$PlaceOfSupply", "V_POS"),
              ("FV17", "$EnteredBy", "V_ENTEREDBY"), ("FV18", "$AlteredBy", "V_ALTEREDBY")]
LED_FIELDS = [("FL1", "$LedgerName", "L_LEDGER"), ("FL2", AMT, "L_AMOUNT"), ("FL3", "$$String:$IsPartyLedger", "L_ISPARTY")]
BILL_FIELDS = [("FB1", "$Name", "B_NAME"), ("FB2", "$BillType", "B_TYPE"), ("FB3", AMT, "B_AMOUNT"),
               ("FB4", "$$String:$BillCreditPeriod", "B_CREDIT")]
INV_FIELDS = [("FI1", "$StockItemName", "I_ITEM"), ("FI2", "$$NumValue:$ActualQty", "I_AQTY"),
              ("FI3", "$$NumValue:$BilledQty", "I_BQTY"), ("FI4", "$$String:$BilledQty", "I_QTYTXT"),
              ("FI5", "$$NumValue:$Rate", "I_RATE"), ("FI6", "$$NumValue:$Discount", "I_DISC"), ("FI7", AMT, "I_AMOUNT"),
              ("FI8", "$$String:$IsDeemedPositive", "I_INWARD")]

_OPT = {}   # company -> optional fields this company's Tally gives (set by fetch() from tally_capabilities)

def _opt_fetch(opt):
    """Sub-collections the optional expressions read ($$CollectionField:$X:First:<Coll>) must be fetched too."""
    out = []
    for lvl, pre in (("V", ""), ("I", "AllInventoryEntries."), ("L", "AllLedgerEntries.")):
        for _, expr, _ in opt.get(lvl, []):
            m = re.search(r":(?:First|Last|\d+):(\w+)\s*$", expr)
            if m and (pre + m.group(1)) not in out: out.append(pre + m.group(1))
    return "".join(", " + x for x in out)

def voucher_report_req(company, frm, to, extra_filter=None, opt=None):
    """Slim voucher export: one Report that walks Voucher -> AllLedgerEntries -> BillAllocations and
    Voucher -> AllInventoryEntries and emits only the tags above (~0.5 KB/voucher instead of ~43 KB).
    opt: optional fields {"V"|"L"|"I": [(name, expr, tag)]}; default = what this company's Tally was found to give."""
    opt = _OPT.get(company, {}) if opt is None else opt
    VF, LF, IF = VCH_FIELDS + opt.get("V", []), LED_FIELDS + opt.get("L", []), INV_FIELDS + opt.get("I", [])
    def line(nm, flds, explode=""):
        return (f'<LINE NAME="{nm}"><FIELDS>{",".join(f[0] for f in flds)}</FIELDS>{explode}</LINE>'
                + "".join(_fld(*f) for f in flds))
    filt = ""
    if extra_filter:
        filt = f'<FILTERS>FAExtra</FILTERS>'
    tdl = ('<REPORT NAME="FAVchRpt"><FORMS>FAVchForm</FORMS></REPORT>'
           '<FORM NAME="FAVchForm"><PARTS>FAVchPart</PARTS><XMLTAG>FAVCH</XMLTAG></FORM>'
           '<PART NAME="FAVchPart"><LINES>FAVchLine</LINES><REPEAT>FAVchLine : FAVchColl</REPEAT><SCROLLED>Vertical</SCROLLED></PART>'
           + line("FAVchLine", VF, "<EXPLODE>FALedPart</EXPLODE><EXPLODE>FAInvPart</EXPLODE>")
           + '<PART NAME="FALedPart"><LINES>FALedLine</LINES><REPEAT>FALedLine : AllLedgerEntries</REPEAT><SCROLLED>Vertical</SCROLLED></PART>'
           + line("FALedLine", LF, "<EXPLODE>FABillPart</EXPLODE>")
           + '<PART NAME="FABillPart"><LINES>FABillLine</LINES><REPEAT>FABillLine : BillAllocations</REPEAT><SCROLLED>Vertical</SCROLLED></PART>'
           + line("FABillLine", BILL_FIELDS)
           + '<PART NAME="FAInvPart"><LINES>FAInvLine</LINES><REPEAT>FAInvLine : AllInventoryEntries</REPEAT><SCROLLED>Vertical</SCROLLED></PART>'
           + line("FAInvLine", IF)
           + f'<COLLECTION NAME="FAVchColl"><TYPE>Voucher</TYPE><FETCH>AlterId, MasterId, PartyLedgerName, Narration, IsCancelled, IsOptional, IsDeleted, Reference, ReferenceDate, PartyGSTIN, PlaceOfSupply, EnteredBy, AlteredBy, AllLedgerEntries, AllLedgerEntries.BillAllocations, AllInventoryEntries{_opt_fetch(opt)}</FETCH>{filt}</COLLECTION>')
    if extra_filter:
        tdl += f'<SYSTEM TYPE="Formulae" NAME="FAExtra">{esc(extra_filter)}</SYSTEM>'
    return envelope("Data", "FAVchRpt", company, frm, to, tdl)

_BASE_V = {t[2][2:] for t in VCH_FIELDS}

def parse_voucher_report(xml_text, company_id):
    """Sequential parse of the slim report: V_* starts a voucher, L_* a ledger line, B_* a bill, I_* an inventory line."""
    root = ET.fromstring(xml_text)
    V, L, B, I = [], [], [], []
    cur = led = bill = inv = None
    for el in root.iter():
        tag = el.tag; val = (el.text or "").strip()
        if tag == "V_GUID":
            cur = {"GUID": val, "lines": 0, "inv": 0}; V.append(cur); led = inv = bill = None; continue
        if cur is None: continue
        if tag.startswith("V_"):
            cur[tag[2:]] = val
        elif tag == "L_LEDGER":
            cur["lines"] += 1; led = {"voucher_key": cur["GUID"], "line_seq": cur["lines"], "ledger": val}; L.append(led); bill = None
        elif tag.startswith("L_") and led is not None:
            led[tag[2:].lower()] = val
        elif tag == "B_NAME" and led is not None:
            bill = {"voucher_key": cur["GUID"], "line_seq": led["line_seq"], "ledger": led["ledger"], "bill_name": val}; B.append(bill)
        elif tag.startswith("B_") and bill is not None:
            bill["bill_" + tag[2:].lower()] = val
        elif tag == "I_ITEM":
            cur["inv"] = cur.get("inv", 0) + 1
            inv = {"voucher_key": cur["GUID"], "inv_seq": cur["inv"], "item": val}; I.append(inv)
        elif tag.startswith("I_") and inv is not None:
            inv[tag[2:].lower()] = val
    out_v = []
    for v in V:
        d = tdate(v.get("DATE", ""))
        lines = [x for x in L if x["voucher_key"] == v["GUID"]] if len(V) < 50 else None
        out_v.append({"GUID": v["GUID"], "MASTERID": v.get("MASTERID", ""), "ALTERID": v.get("ALTERID", ""), "DATE": d,
                      "VOUCHERTYPENAME": v.get("TYPE", ""), "BASETYPE": v.get("BASETYPE", ""), "VOUCHERNUMBER": v.get("NO", ""),
                      "REFERENCE": v.get("REF", ""), "REFERENCEDATE": tdate(v.get("REFDATE", "")), "PARTYLEDGERNAME": v.get("PARTY", ""),
                      "NARRATION": v.get("NARR", ""), "ISCANCELLED": v.get("CANCELLED", ""), "ISOPTIONAL": v.get("OPTIONAL", ""),
                      "ISINVOICE": v.get("INVOICE", ""), "PARTYGSTIN": v.get("GSTIN", ""), "PLACEOFSUPPLY": v.get("POS", ""),
                      "ENTEREDBY": v.get("ENTEREDBY", ""), "ALTEREDBY": v.get("ALTEREDBY", ""), "voucher_key": v["GUID"]})
        for k_, x_ in v.items():                       # optional fields (tally_capabilities): lower-case columns
            if k_ not in _BASE_V and k_ not in ("GUID", "lines", "inv"):
                out_v[-1][k_.lower()] = tdate(x_) if k_.endswith("_DATE") or k_.endswith("_DUE") else x_
    tot = {}
    for x in L:
        x["amount"] = num(x.get("amount")); x["dr_cr"] = "Dr" if x["amount"] < 0 else "Cr"
        t = tot.setdefault(x["voucher_key"], [0.0, 0.0])
        if x["amount"] < 0: t[0] += -x["amount"]
        else: t[1] += x["amount"]
    party = {}
    for x in L:
        if str(x.get("isparty", "")).lower() == "yes" and x["voucher_key"] not in party:
            party[x["voucher_key"]] = x["ledger"]
    for v in out_v:
        t = tot.get(v["voucher_key"], [0.0, 0.0]); v["total_debit"], v["total_credit"] = round(t[0], 2), round(t[1], 2)
        if not v["PARTYLEDGERNAME"]: v["PARTYLEDGERNAME"] = party.get(v["voucher_key"], "")
    for b in B: b["amount"] = num(b.pop("bill_amount", "")); b["bill_type"] = b.pop("bill_type", ""); b["credit_period"] = b.pop("bill_credit", "")
    for i in I:
        i["actual_qty"] = num(i.pop("aqty", "")); i["billed_qty"] = num(i.pop("bqty", "")); i["rate"] = num(i.get("rate"))
        i["discount_pct"] = num(i.pop("disc", "")); i["amount"] = num(i.get("amount")); i["unit"] = qty_unit(i.pop("qtytxt", ""))[1]
        i["is_inward"] = i.pop("inward", "")
        for k_ in [k for k in i if k.endswith("_due") or k.endswith("_date")]: i[k_] = tdate(i[k_])
    return out_v, L, B, I, []

IDX_FIELDS = [("FX1", "$Guid", "V_GUID"), ("FX2", "$AlterId", "V_ALTERID"), ("FX3", "$Date", "V_DATE")]

def voucher_index_req(company, frm, to):
    """Light list of every voucher (GUID, AlterID, date only, ~130 bytes each): used to find deleted vouchers and any change
    the AlterID request missed, without downloading the full history."""
    tdl = ('<REPORT NAME="FAVchIdx"><FORMS>FAIdxForm</FORMS></REPORT>'
           '<FORM NAME="FAIdxForm"><PARTS>FAIdxPart</PARTS><XMLTAG>FAIDX</XMLTAG></FORM>'
           '<PART NAME="FAIdxPart"><LINES>FAIdxLine</LINES><REPEAT>FAIdxLine : FAIdxColl</REPEAT><SCROLLED>Vertical</SCROLLED></PART>'
           f'<LINE NAME="FAIdxLine"><FIELDS>{",".join(f[0] for f in IDX_FIELDS)}</FIELDS></LINE>' + "".join(_fld(*f) for f in IDX_FIELDS)
           + '<COLLECTION NAME="FAIdxColl"><TYPE>Voucher</TYPE><FETCH>AlterId</FETCH></COLLECTION>')
    return envelope("Data", "FAVchIdx", company, frm, to, tdl)

def parse_voucher_index(xml_text):
    out, cur = [], None
    for el in ET.fromstring(xml_text).iter():
        v = (el.text or "").strip()
        if el.tag == "V_GUID": cur = {"voucher_key": v, "ALTERID": "", "DATE": ""}; out.append(cur)
        elif cur is not None and el.tag == "V_ALTERID": cur["ALTERID"] = v
        elif cur is not None and el.tag == "V_DATE": cur["DATE"] = tdate(v)
    return out

def probe_vouchers(cfg, co, windows=None):
    """Tries several request styles for vouchers in a date window and reports which ones return
    vouchers inside that window. Writes logs/voucher_probe.json. Used by doctor.
    Default windows: the last 30 days and the same month one year earlier."""
    if windows is None:
        t = dt.date.today(); y = t.replace(year=t.year - 1, day=1)
        windows = (((t - dt.timedelta(days=30)).strftime("%Y%m%d"), t.strftime("%Y%m%d")),
                   (y.strftime("%Y%m%d"), ((y.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)).strftime("%Y%m%d")))
    fetch = VCH_FETCH
    def coll(frm, to, sv_style, filt):
        if sv_style == "ymd":
            sv = f"<SVFROMDATE>{frm}</SVFROMDATE><SVTODATE>{to}</SVTODATE>"
        else:
            sv = f'<SVFROMDATE TYPE="Date">{tally_d(frm)}</SVFROMDATE><SVTODATE TYPE="Date">{tally_d(to)}</SVTODATE>'
        f = ""
        if filt == "literal":
            f = f'<FILTERS>W</FILTERS></COLLECTION><SYSTEM TYPE="Formulae" NAME="W">{esc(chr(36)+"Date >= "+chr(36)*2+"Date:" + chr(34)+tally_d(frm)+chr(34) + " AND "+chr(36)+"Date <= "+chr(36)*2+"Date:"+chr(34)+tally_d(to)+chr(34))}</SYSTEM>'
        elif filt == "isbetween":
            f = f'<FILTERS>W</FILTERS></COLLECTION><SYSTEM TYPE="Formulae" NAME="W">{esc("NOT "+chr(36)*2+"IsLess:"+chr(36)+"Date:"+chr(36)*2+"Date:"+chr(34)+tally_d(frm)+chr(34)+" AND NOT "+chr(36)*2+"IsGreater:"+chr(36)+"Date:"+chr(36)*2+"Date:"+chr(34)+tally_d(to)+chr(34))}</SYSTEM>'
        else:
            f = "</COLLECTION>"
        tdl = f'<COLLECTION NAME="FAV" ISMODIFY="No"><TYPE>Voucher</TYPE><FETCH>{fetch}</FETCH>{f}'
        return (f"<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>FAV</ID></HEADER>"
                f"<BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT><SVCURRENTCOMPANY>{esc(co)}</SVCURRENTCOMPANY>"
                f"{sv}</STATICVARIABLES><TDL><TDLMESSAGE>{tdl}</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>")
    out = []
    for frm, to in windows:
        for sv_style in ("ymd", "typed"):
            for filt in ("none", "literal", "isbetween"):
                try:
                    raw, _ = post(coll(frm, to, sv_style, filt), cfg, timeout=90)
                    V = parse_vouchers(clean_xml(raw), "x", ["DATE", "VOUCHERTYPENAME"])[0]
                    ds = sorted(v["DATE"] for v in V if v["DATE"])
                    lo, hi = f"{frm[:4]}-{frm[4:6]}-{frm[6:]}", f"{to[:4]}-{to[4:6]}-{to[6:]}"
                    inside = sum(1 for d in ds if lo <= d <= hi)
                    rec = {"window": f"{frm}-{to}", "sv": sv_style, "filter": filt, "bytes": len(raw), "vouchers": len(V),
                           "inside": inside, "min": ds[0] if ds else "", "max": ds[-1] if ds else ""}
                except Exception as e:
                    rec = {"window": f"{frm}-{to}", "sv": sv_style, "filter": filt, "error": str(e)[:200]}
                out.append(rec); print("   probe", rec)
    json.dump(out, open(os.path.join(ROOT, "logs", "voucher_probe.json"), "w"), indent=1)
    return out

def tally_d(yyyymmdd):
    """20240401 -> 1-Apr-2024 (the format Tally accepts everywhere)"""
    d = dt.datetime.strptime(yyyymmdd, "%Y%m%d").date()
    return f"{d.day}-{d.strftime('%b')}-{d.year}"

class TallyError(Exception):
    def __init__(self, msg, fix=""):
        super().__init__(msg); self.fix = fix

def _guard(xml_req: str):
    """Safety: refuse anything that is not a pure Export request."""
    up = xml_req.upper()
    if "<TALLYREQUEST>EXPORT</TALLYREQUEST>" not in up.replace(" ", "") or "IMPORTDATA" in up or "<TALLYREQUEST>IMPORT" in up:
        raise TallyError("Blocked: only Export (read-only) requests are allowed by this connector.")

def post(xml_req, cfg, timeout=None):
    _guard(xml_req)
    # PLAN / REPLAY modes let a PC without Python fetch via PowerShell (scripts/tally_fetch_raw.ps1):
    #   FA_MODE=plan   -> write each request to requests/<sha1>.xml (no network)
    #   FA_MODE=replay -> read Tally's saved answer from responses/<sha1>.xml
    mode = os.environ.get("FA_MODE", "")
    if mode in ("plan", "replay"):
        h = hashlib.sha1(xml_req.encode("utf-8")).hexdigest()[:16]
        if mode == "plan":
            os.makedirs(os.path.join(ROOT, "requests"), exist_ok=True)
            open(os.path.join(ROOT, "requests", h + ".xml"), "w", encoding="utf-8").write(xml_req)
            return b"<ENVELOPE></ENVELOPE>", 1
        fp = os.path.join(ROOT, "responses", h + ".xml")
        if not os.path.exists(fp):
            raise TallyError(f"No saved Tally response for request {h}.", "Ask Claude to check the Tally connection again.")
        return open(fp, "rb").read(), 1
    url = f"http://{cfg['host']}:{cfg['port']}"
    body = xml_req.encode("utf-8")
    last = None
    for attempt in range(1, cfg["retries"] + 1):
        try:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "text/xml;charset=utf-8"})
            with urllib.request.urlopen(req, timeout=timeout or cfg["timeout"]) as r:
                raw = r.read()
            time.sleep(cfg["pause"])
            return raw, attempt
        except (socket.timeout, TimeoutError) as e:
            # Do NOT resend after a timeout: Tally is still working on the first request and a resend
            # queues a second copy behind it (this can freeze Tally).
            raise TallyError(f"Tally did not answer within {timeout or cfg['timeout']}s (request still running inside Tally).",
                             "Wait for Tally to become responsive, then run again. If it stays frozen, restart TallyPrime.")
        except (urllib.error.URLError, ConnectionError) as e:
            if isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError)):
                raise TallyError(f"Tally did not answer within {timeout or cfg['timeout']}s.", "Wait, then run again; restart TallyPrime if frozen.")
            last = e
            time.sleep(2 ** attempt)
    raise TallyError(f"No response from Tally at {url} after {cfg['retries']} tries ({last}).",
                     "Open TallyPrime, load the company, and enable F1 > Settings > Connectivity > "
                     "Client/Server configuration > TallyPrime acts as Server (or Both), Port 9000. "
                     "Close any open Tally dialog box, then try again.")

def check_body(txt):
    u = txt.upper()
    if "<LINEERROR>" in u:
        m = re.search(r"<LINEERROR>(.*?)</LINEERROR>", txt, re.S | re.I)
        raise TallyError("Tally returned an error: " + (m.group(1).strip() if m else "LINEERROR"),
                         "Usually the company name is wrong or the company is not open in Tally.")
    if "<RESPONSE>" in u and "UNKNOWN REQUEST" in u:
        raise TallyError("Tally did not understand the request (Unknown Request).",
                         "Tally may be in Education mode or an old version; update TallyPrime.")
    if "COULD NOT FIND" in u and "REPORT" in u:
        raise TallyError("Tally could not find the requested report.", "Check the report name in data_requirements.yaml.")

def envelope(kind, ident, company=None, frm=None, to=None, tdl=""):
    sv = "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
    if company: sv += f"<SVCURRENTCOMPANY>{esc(company)}</SVCURRENTCOMPANY>"
    if frm: sv += f'<SVFROMDATE TYPE="Date">{tally_d(frm)}</SVFROMDATE>'
    if to: sv += f'<SVTODATE TYPE="Date">{tally_d(to)}</SVTODATE>'
    t = f"<TDL><TDLMESSAGE>{tdl}</TDLMESSAGE></TDL>" if tdl else ""
    return (f"<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>{kind}</TYPE>"
            f"<ID>{esc(ident)}</ID></HEADER><BODY><DESC><STATICVARIABLES>{sv}</STATICVARIABLES>{t}"
            f"</DESC></BODY></ENVELOPE>")

def collection_req(name, tally_type, fields, company=None, frm=None, to=None, filt=None):
    nm = "".join(f"<NATIVEMETHOD>{f}</NATIVEMETHOD>" for f in fields)   # 'X.*' pulls a sub-list (e.g. LEDGSTREGDETAILS.*)
    fl = ""
    if filt:
        fl = f"<FILTERS>FAFilt</FILTERS>"
    tdl = (f'<COLLECTION NAME="{name}" ISMODIFY="No"><TYPE>{tally_type}</TYPE>{nm}{fl}</COLLECTION>')
    if filt:
        tdl += f'<SYSTEM TYPE="Formulae" NAME="FAFilt">{esc(filt)}</SYSTEM>'
    return envelope("Collection", name, company, frm, to, tdl)

VCH_FETCH = ("GUID, MASTERID, ALTERID, DATE, VOUCHERTYPENAME, VOUCHERNUMBER, REFERENCE, REFERENCEDATE, PARTYLEDGERNAME, "
             "NARRATION, ISCANCELLED, ISOPTIONAL, ISINVOICE, ISDELETED, PARTYGSTIN, PLACEOFSUPPLY, ENTEREDBY, ALTEREDBY, "
             "ALLLEDGERENTRIES.*, LEDGERENTRIES.*, ALLINVENTORYENTRIES.*, INVENTORYENTRIES.*")

def daybook_req(company, frm, to, extra_filter=None):
    """Vouchers for an explicit date window. (The built-in 'Day Book' report ignores SVFROMDATE/SVTODATE
    and returns only the current Tally date, so a custom Voucher collection with a date filter is used.)"""
    filt = f'$Date >= $$Date:"{tally_d(frm)}" AND $Date <= $$Date:"{tally_d(to)}"'
    tdl = (f'<COLLECTION NAME="FAVouchers" ISMODIFY="No"><TYPE>Voucher</TYPE><FETCH>{VCH_FETCH}</FETCH>'
           f'<FILTERS>FADateWin{",FAExtra" if extra_filter else ""}</FILTERS></COLLECTION>'
           f'<SYSTEM TYPE="Formulae" NAME="FADateWin">{esc(filt)}</SYSTEM>')
    if extra_filter:
        tdl += f'<SYSTEM TYPE="Formulae" NAME="FAExtra">{esc(extra_filter)}</SYSTEM>'
    return envelope("Collection", "FAVouchers", company, frm, to, tdl)

# ---------------------------------------------------------------- parsing
def num(s):
    if s is None: return 0.0
    s = str(s).strip().replace(",", "").replace("(-)", "-")
    m = re.match(r"^\(?-?[0-9.]+", s)
    if not m: return 0.0
    v = m.group(0).replace("(", "")
    try: return float(v)
    except ValueError: return 0.0

def qty_unit(s):
    s = (s or "").strip()
    m = re.match(r"^(-?[0-9.,]+)\s*(.*)$", s)
    return (num(m.group(1)), m.group(2).split("=")[0].strip()) if m else (0.0, "")

def tdate(s):
    s = (s or "").strip()
    for f in ("%Y%m%d", "%d-%b-%Y", "%d-%b-%y", "%Y-%m-%d"):
        try: return dt.datetime.strptime(s, f).date().isoformat()
        except ValueError: pass
    return ""

def txt(el, tag):
    c = el.find(tag)
    return (c.text or "").strip() if c is not None and c.text else ""

def flat_master(el, fields):
    row = {}
    for f in [x for x in fields if not x.endswith(".*")]:
        c = el.find(f)
        if c is None:
            c = el.find(f + ".LIST")
        if c is None:
            row[f] = el.get(f, "")
        elif len(c):
            row[f] = " | ".join((x.text or "").strip() for x in c.iter() if x.text and x.text.strip())
        else:
            row[f] = (c.text or "").strip()
    row["NAME"] = row.get("NAME") or el.get("NAME", "")
    if el.tag == "STOCKITEM": _item_gst(el, row)
    if el.tag == "COMPANY" and "GSTREGISTRATIONNUMBER" in row and not row["GSTREGISTRATIONNUMBER"]:
        for t in ("GSTIN", "GSTREGISTRATIONNUMBER"):
            hit = el.find(".//" + t)
            if hit is not None and hit.text: row["GSTREGISTRATIONNUMBER"] = hit.text.strip(); break
    # Tally Prime keeps GSTIN / bank details in sub-lists; search them if the top tag is empty
    for alt, tags in {"PARTYGSTIN": ["GSTIN"], "LEDSTATENAME": ["STATE"], "ADDRESS": ["ADDRESS"], "IFSCODE": ["IFSCODE", "IFSCCODE"], "ACCOUNTNUMBER": ["ACCOUNTNUMBER"],
                      "BANKNAME": ["BANKNAME"], "GSTREGISTRATIONTYPE": ["GSTREGISTRATIONTYPE"]}.items():
        if alt in row and not row[alt]:
            for t in tags:
                hit = el.find(".//" + t)
                if hit is not None and hit.text:
                    row[alt] = hit.text.strip(); break
    return row

def _item_gst(el, row):
    """Stock item GST as Tally holds it: the latest GST details (HSN, taxability, IGST rate). Older and newer TallyPrime
    releases keep these in different sub-lists, so every place is searched; blank when the item has none."""
    hsn = [x.text.strip() for x in el.iter("HSNCODE") if x.text and x.text.strip()]
    if hsn: row["HSNCODE"] = hsn[-1]
    tax = [x.text.strip() for x in el.iter("TAXABILITY") if x.text and x.text.strip()]
    row["GST_TAXABILITY"] = tax[-1] if tax else ""
    rate = ""
    for rd in el.iter("RATEDETAILS.LIST"):
        head = (txt(rd, "GSTRATEDUTYHEAD") or "").upper()
        if head in ("IGST", "INTEGRATED TAX") and txt(rd, "GSTRATE"): rate = txt(rd, "GSTRATE")
    row["GST_IGST_RATE"] = rate
    for drop in ("GSTDETAILS", "FULLPRICELIST", "HSNDETAILS"):
        row.pop(drop, None)

def parse_price_lists(xml_text):
    """Price levels on stock items (Tally: Stock Item > Price List), one row per item / price level / date / slab."""
    root = ET.fromstring(xml_text); out = []
    for el in root.iter("STOCKITEM"):
        item = el.get("NAME", "") or txt(el, "NAME")
        for pl in el.iter("FULLPRICELIST.LIST"):
            lvl, d = txt(pl, "PRICELEVEL"), tdate(txt(pl, "DATE"))
            for s in pl.iter("PRICELEVELLIST.LIST"):
                r_, unit = qty_unit(txt(s, "RATE").split("/")[0])
                if not (r_ or lvl): continue
                out.append({"item": item, "price_level": lvl, "applicable_from": d, "rate": r_,
                            "rate_text": txt(s, "RATE"), "discount_pct": num(txt(s, "DISCOUNT")),
                            "from_qty": txt(s, "STARTINGFROM"), "to_qty": txt(s, "ENDINGAT")})
    return out

def parse_collection(xml_text, tally_type, fields):
    root = ET.fromstring(xml_text)
    out = []
    for el in root.iter(tally_type.upper()):
        out.append(flat_master(el, fields))
    return out

LEDGER_LISTS = ("ALLLEDGERENTRIES.LIST", "LEDGERENTRIES.LIST")
INV_LISTS = ("ALLINVENTORYENTRIES.LIST", "INVENTORYENTRIES.LIST", "INVENTORYENTRIESIN.LIST", "INVENTORYENTRIESOUT.LIST")

def parse_vouchers(xml_text, company_id, fields):
    root = ET.fromstring(xml_text)
    V, L, B, I, K = [], [], [], [], []
    for v in root.iter("VOUCHER"):
        if not len(v) or v.find("DATE") is None:   # skip <CMPINFO><VOUCHER>0</VOUCHER> header counters
            continue
        h = {f: txt(v, f) for f in fields}
        h["GUID"] = h.get("GUID") or v.get("REMOTEID", "")
        h["VOUCHERTYPENAME"] = h.get("VOUCHERTYPENAME") or v.get("VCHTYPE", "")
        h["DATE"] = tdate(h.get("DATE"))
        h["REFERENCEDATE"] = tdate(h.get("REFERENCEDATE"))
        key = h["GUID"] or hashlib.sha1(f"{company_id}|{h['VOUCHERTYPENAME']}|{h.get('VOUCHERNUMBER')}|{h['DATE']}".encode()).hexdigest()
        h["voucher_key"] = key
        h["ACTION"] = v.get("ACTION", "")
        tot_dr = tot_cr = 0.0
        seq = 0
        for lt in LEDGER_LISTS:
            for le in v.findall(lt):
                seq += 1
                amt = num(txt(le, "AMOUNT"))
                if amt < 0: tot_dr += -amt
                else: tot_cr += amt
                lname = txt(le, "LEDGERNAME")
                L.append({"voucher_key": key, "line_seq": seq, "ledger": lname, "amount": amt,
                          "dr_cr": "Dr" if amt < 0 else "Cr", "is_party": txt(le, "ISPARTYLEDGER"),
                          "gst_rate": txt(le, "RATEOFINVOICETAX") or txt(le, "GSTRATE")})
                for bseq, ba in enumerate(le.findall("BILLALLOCATIONS.LIST"), 1):
                    if not txt(ba, "NAME") and not txt(ba, "AMOUNT"): continue
                    B.append({"voucher_key": key, "line_seq": seq, "bill_seq": bseq, "ledger": lname,
                              "bill_name": txt(ba, "NAME"), "bill_type": txt(ba, "BILLTYPE"),
                              "amount": num(txt(ba, "AMOUNT")), "credit_period": txt(ba, "BILLCREDITPERIOD")})
                for ka in le.findall("BANKALLOCATIONS.LIST"):
                    if not (txt(ka, "INSTRUMENTNUMBER") or txt(ka, "TRANSACTIONTYPE")): continue
                    K.append({"voucher_key": key, "line_seq": seq, "ledger": lname,
                              "instrument_no": txt(ka, "INSTRUMENTNUMBER"), "instrument_date": tdate(txt(ka, "INSTRUMENTDATE")),
                              "bank": txt(ka, "BANKNAME"), "mode": txt(ka, "TRANSACTIONTYPE"),
                              "payee_ifsc": txt(ka, "IFSCODE"), "payee_account": txt(ka, "ACCOUNTNUMBER"),
                              "amount": num(txt(ka, "AMOUNT"))})
                # inventory nested under ledger entries (invoice mode)
                for lt2 in INV_LISTS:
                    for ie in le.findall(lt2):
                        I.append(_inv(key, len(I) + 1, ie, lname))
        for lt in INV_LISTS:
            for ie in v.findall(lt):
                acc = ie.find("ACCOUNTINGALLOCATIONS.LIST")
                I.append(_inv(key, len(I) + 1, ie, txt(acc, "LEDGERNAME") if acc is not None else ""))
        h["total_debit"], h["total_credit"] = round(tot_dr, 2), round(tot_cr, 2)
        V.append(h)
    return V, L, B, I, K

def _inv(key, seq, ie, ledger):
    aq, au = qty_unit(txt(ie, "ACTUALQTY"))
    bq, bu = qty_unit(txt(ie, "BILLEDQTY"))
    rate, _ = qty_unit(txt(ie, "RATE").split("/")[0])
    ba = ie.find("BATCHALLOCATIONS.LIST")
    return {"voucher_key": key, "inv_seq": seq, "item": txt(ie, "STOCKITEMNAME"), "ledger": ledger,
            "actual_qty": aq, "billed_qty": bq or aq, "unit": au or bu, "rate": rate,
            "discount_pct": num(txt(ie, "DISCOUNT")), "amount": num(txt(ie, "AMOUNT")),
            "is_inward": txt(ie, "ISDEEMEDPOSITIVE"), "hsn": txt(ie, "GSTHSNNAME") or txt(ie, "HSNCODE"),
            "godown": txt(ba, "GODOWNNAME") if ba is not None else "", "batch": txt(ba, "BATCHNAME") if ba is not None else "",
            "order_no": txt(ba, "ORDERNO") if ba is not None else "",
            "tracking_no": txt(ba, "TRACKINGNUMBER") if ba is not None else "",
            "order_due": tdate(txt(ba, "ORDERDUEDATE")) if ba is not None else ""}

def parse_companies(xml_text):
    root = ET.fromstring(xml_text)
    names = [ (c.get("NAME") or txt(c, "NAME")) for c in root.iter("COMPANY")]
    if not names:  # List of Companies report form
        names = [ (e.text or "").strip() for e in root.iter() if e.tag in ("COMPANYNAME", "SVCURRENTCOMPANY") and e.text]
    return [n for n in dict.fromkeys(names) if n]

# ---------------------------------------------------------------- run bookkeeping
def safe_name(n): return re.sub(r"[^A-Za-z0-9._-]+", "_", n).strip("_")[:80]

def company_dir(company): return os.path.join(ROOT, "companies", safe_name(company))

def log_failure(company, step, dataset, req, body, diag, retried=True):
    d = os.path.join(company_dir(company or "_GLOBAL"), "sync"); os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "failures.csv"); new = not os.path.exists(p)
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new: w.writerow(["at", "company", "step", "dataset", "request_xml", "response_head", "diagnosis", "retried", "resolved"])
        w.writerow([dt.datetime.now().isoformat(timespec="seconds"), company, step, dataset, req[:800], (body or "")[:500], diag, retried, False])

def write_csv(path, rows, extra):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rows = [dict(r, **extra) for r in rows]
    cols = list(dict.fromkeys(k for r in rows for k in r)) if rows else list(extra)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols); w.writeheader(); w.writerows(rows)
    return len(rows)

def months(frm, to):
    a = dt.datetime.strptime(frm, "%Y%m%d").date(); b = dt.datetime.strptime(to, "%Y%m%d").date()
    cur = a
    while cur <= b:
        nxt = (cur.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        yield cur.strftime("%Y%m%d"), min(nxt - dt.timedelta(days=1), b).strftime("%Y%m%d")
        cur = nxt

# ---------------------------------------------------------------- commands
def cmd_companies(cfg, quiet=False):
    raw, _ = post(collection_req("FACompanies", "Company", ["NAME", "GUID", "STARTINGFROM", "BOOKSFROM"]), cfg, timeout=30)
    t = clean_xml(raw); check_body(t)
    rows = [r for r in parse_collection(t, "Company", ["NAME", "GUID", "STARTINGFROM", "BOOKSFROM"]) if r.get("NAME", "").strip()]
    if not quiet:
        print(f"{len(rows)} company(ies) open in Tally:")
        for r in rows: print(f"  - {r['NAME']}  (books from {tdate(r.get('BOOKSFROM')) or '?'})")
    return rows

# ---------------------------------------------------------------- windowed voucher fetch (large companies, first fetch)
# Why: one request for a company's whole history returns ~0.8 KB per voucher (36 MB for 44k vouchers). A company with a few
# hundred thousand vouchers would mean one multi-hundred-MB answer, which can freeze Tally or time out. So vouchers (and
# orders) are fetched in date windows that are sized to the company, checked, de-duplicated and resumable.
#   1. Windows: from the stored monthly census when there is one (~window_max_vouchers per request), else financial quarters.
#   2. A window that takes longer than window_timeout is not resent at once (Tally is still working on it): wait until
#      Tally answers again, then split that window in half (down to one day). A window that comes back larger than the
#      targets makes every later window smaller.
#   3. Every voucher must fall inside its window; windows must cover the whole range with no gap and no overlap;
#      vouchers are de-duplicated by GUID.
#   4. Some Tally installs (seen on TallyPrime Educational) ignore date windows. That is detected on the first window and
#      remembered per Tally (logs/tally_capabilities.json); such a Tally keeps the one-request method.
#   5. Each finished window is saved and listed in checkpoint_<dataset>.json. If the fetch stops (Tally closed, PC asleep),
#      the run is marked INCOMPLETE (never committed to data/) and the next fetch within 48 hours resumes it.
CAPS_FILE = os.path.join(ROOT, "logs", "tally_capabilities.json")
ORDER_FILTER = "$$IsSalesOrder:$VoucherTypeName OR $$IsPurcOrder:$VoucherTypeName"

def _d(s): return dt.datetime.strptime(s, "%Y%m%d").date()
def _ymd(d): return d.strftime("%Y%m%d")
def _iso(s): return f"{s[:4]}-{s[4:6]}-{s[6:]}"
def _ndays(a, b): return (_d(b) - _d(a)).days + 1

def split_window(a, b):
    """Two halves with no gap and no overlap (a window of one day cannot be split)."""
    n = _ndays(a, b)
    if n < 2: return [(a, b)]
    mid = _d(a) + dt.timedelta(days=n // 2 - 1)
    return [(a, _ymd(mid)), (_ymd(mid + dt.timedelta(days=1)), b)]

def quarters(frm, to):
    """Calendar quarters (= financial-year quarters Apr-Jun, Jul-Sep, Oct-Dec, Jan-Mar), clipped to frm..to."""
    out, cur, end = [], _d(frm), _d(to)
    while cur <= end:
        m = cur.month + (3 - (cur.month - 1) % 3); y = cur.year + (1 if m > 12 else 0); m = m - 12 if m > 12 else m
        nxt = dt.date(y, m, 1)
        out.append((_ymd(cur), _ymd(min(nxt - dt.timedelta(days=1), end)))); cur = nxt
    return out

def _jread(p, d):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return d

def _jwrite(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f: json.dump(o, f, indent=1)
    os.replace(p + ".tmp", p)

def plan_windows(company, frm, to, max_v):
    """Windows for [frm, to]: sized from the stored monthly census (state/census.csv) when it exists, else FY quarters."""
    cp = os.path.join(company_dir(company), "state", "census.csv"); per = {}
    if os.path.exists(cp):
        with open(cp, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                m = str(r.get("period", ""))[:7]
                try: per[m] = per.get(m, 0) + int(float(r.get("count") or 0))
                except ValueError: pass
    if not per: return quarters(frm, to), "quarters (first fetch: no stored census yet)"
    wins, cur_a, cur_n = [], None, 0
    for a, b in months(frm, to):
        c = per.get(f"{a[:4]}-{a[4:6]}", 0)
        if c > max_v:                                                     # a busy month: split it by days
            if cur_a: wins.append((cur_a, prev_b)); cur_a, cur_n = None, 0
            parts = int(-(-c // max_v)); n = _ndays(a, b); step = max(1, -(-n // parts)); d0 = _d(a)
            while d0 <= _d(b):
                d1 = min(d0 + dt.timedelta(days=step - 1), _d(b)); wins.append((_ymd(d0), _ymd(d1))); d0 = d1 + dt.timedelta(days=1)
            continue
        if cur_a and cur_n + c > max_v: wins.append((cur_a, prev_b)); cur_a, cur_n = None, 0
        if not cur_a: cur_a = a
        cur_n += c; prev_b = b
    if cur_a: wins.append((cur_a, prev_b))
    return wins, f"stored census ({len(per)} months, about {max_v:,} vouchers per request)"

def coverage_gaps(wins, frm, to):
    """[] when the windows cover frm..to exactly once; otherwise a list of problems."""
    w = sorted(wins); errs = []
    if not w: return ["no windows"]
    if w[0][0] != frm: errs.append(f"starts {w[0][0]}, expected {frm}")
    if w[-1][1] != to: errs.append(f"ends {w[-1][1]}, expected {to}")
    for (a1, b1), (a2, b2) in zip(w, w[1:]):
        if _d(a2) != _d(b1) + dt.timedelta(days=1): errs.append(f"{'gap' if _d(a2) > _d(b1) + dt.timedelta(days=1) else 'overlap'} between {b1} and {a2}")
    return errs

def tally_key(cfg): return f"{cfg['host']}:{cfg['port']}"

def window_capability(cfg):
    return (_jread(CAPS_FILE, {}).get(tally_key(cfg)) or {}).get("windows_ok")

def set_window_capability(cfg, ok, detail):
    c = _jread(CAPS_FILE, {}); c[tally_key(cfg)] = {"windows_ok": ok, "detail": detail, "checked_at": dt.datetime.now().isoformat(timespec="seconds")}
    _jwrite(CAPS_FILE, c)

def wait_until_free(cfg, say=print):
    """After a timeout Tally is still exporting. Wait (no new export request) until it answers a tiny request again."""
    t0 = time.time(); ping = collection_req("FACompanies", "Company", ["NAME"])
    while time.time() - t0 < cfg["busy_wait"]:
        time.sleep(min(60, max(2, cfg["busy_wait"] // 15)))
        try:
            post(ping, dict(cfg, retries=1), timeout=30); return True
        except TallyError: say("   Tally is still busy - waiting")
    raise TallyError(f"Tally stayed busy for more than {cfg['busy_wait'] // 60} minutes.",
                     "Let Tally finish (or restart TallyPrime); the next run resumes from the last finished window.")

def latest_resumable(company, max_age_h=48):
    """The newest raw run of this company that stopped part-way and can be resumed: (run_id, raw folder) or None."""
    base = os.path.join(company_dir(company), "raw"); best = None
    if not os.path.isdir(base): return None
    for kind in os.listdir(base):
        if kind.startswith("_"): continue
        for per in os.listdir(os.path.join(base, kind)) if os.path.isdir(os.path.join(base, kind)) else []:
            for rid in os.listdir(os.path.join(base, kind, per)) if os.path.isdir(os.path.join(base, kind, per)) else []:
                m = _jread(os.path.join(base, kind, per, rid, "manifest.json"), {})
                if m.get("status") == "INCOMPLETE" and m.get("resumable"):
                    try: age = (dt.datetime.now() - dt.datetime.fromisoformat(m.get("started_at"))).total_seconds() / 3600
                    except Exception: continue
                    if age <= max_age_h and (best is None or rid > best[0]): best = (rid, os.path.join(base, kind, per, rid), m)
    return best

def fetch_windowed(cfg, company, ds, frm, to, xf, folder, save, allrows, extra, manifest, say=print):
    """Vouchers / orders in checked, resumable windows. Returns the number of vouchers, or None when this Tally ignores
    date windows (the caller then uses the one-request method)."""
    if window_capability(cfg) is False:
        manifest.setdefault("window_mode", {})[ds] = "one request (this Tally ignores date windows)"; return None
    max_v, max_b = cfg["window_max_vouchers"], cfg["window_max_bytes"]
    wins, basis = plan_windows(company, frm, to, max_v)
    ckp = os.path.join(folder, f"checkpoint_{ds}.json"); ck = _jread(ckp, {"windows": []})
    done = {(w["from"], w["to"]): w for w in ck["windows"] if os.path.exists(os.path.join(folder, w["file"]))}
    if done:                                       # resume: keep every finished window, plan only what is not covered yet
        cov = sorted(done); todo, cur = [], _d(frm)
        for a0, b0 in cov + [(_ymd(_d(to) + dt.timedelta(days=1)), _ymd(_d(to) + dt.timedelta(days=1)))]:
            if _d(a0) > cur: todo.append((_ymd(cur), _ymd(_d(a0) - dt.timedelta(days=1))))
            cur = max(cur, _d(b0) + dt.timedelta(days=1))
        wins = sorted(cov + [w for a0, b0 in todo for w in plan_windows(company, a0, b0, max_v)[0]])
        basis += f"; resumed with {len(cov)} finished window(s)"
    queue, stats, seen, n, splits, shrink = list(wins), [], set(), 0, 0, None
    while queue:
        a, b = queue.pop(0)
        if (a, b) not in done and shrink and _ndays(a, b) > shrink:          # earlier windows were too big: go smaller
            queue[:0] = split_window(a, b); continue
        fn = f"{ds}_{a}_{b}.xml"; resumed = (a, b) in done
        if resumed:
            with open(os.path.join(folder, fn), "rb") as f: raw = f.read()
        else:
            r = voucher_report_req(company, a, b, extra_filter=xf); t0 = time.time()
            try:
                raw, _ = post(r, cfg, timeout=cfg["window_timeout"])
            except TallyError as e:
                if "did not answer" not in str(e): raise
                if _ndays(a, b) <= 1:
                    raise TallyError(f"Tally could not export one day ({_iso(a)}) within {cfg['window_timeout']}s.",
                                     "Raise tally.window_timeout_seconds in config/settings.yaml, then run again (it resumes).")
                say(f"   {ds} {a}-{b}: Tally took longer than {cfg['window_timeout']}s - waiting for it, then splitting the window")
                wait_until_free(cfg, say)
                halves = split_window(a, b); queue[:0] = halves; splits += 1
                shrink = min(shrink or 10**6, _ndays(*halves[0])); continue
            save(fn, raw, r)
        t = clean_xml(raw); check_body(t)
        V, L, B, I, K = parse_voucher_report(t, extra["company_id"])
        lo, hi = _iso(a), _iso(b)
        outside = [v for v in V if v["DATE"] and not (lo <= v["DATE"] <= hi)]
        if outside:
            if window_capability(cfg) is not True:                         # not confirmed yet: this Tally ignores date windows
                set_window_capability(cfg, False, f"{company}: {len(outside)} of {len(V)} vouchers outside {lo}..{hi}")
                manifest.setdefault("window_mode", {})[ds] = "one request (this Tally ignores date windows)"
                for x in os.listdir(folder):
                    if x.startswith(ds + "_") and x.endswith(".xml"):
                        try: os.remove(os.path.join(folder, x))
                        except OSError: pass
                manifest["files"] = [f for f in manifest["files"] if not f["file"].startswith(ds + "_")]
                return None
            raise TallyError(f"Tally returned {len(outside)} voucher(s) outside {lo}..{hi}.", "Run a full sync again; if it repeats, report it.")
        if V and not resumed and window_capability(cfg) is None:          # confirmed only by a window that returned vouchers
            set_window_capability(cfg, True, f"{company}: window {lo}..{hi} returned only dates inside it")
        keep = {v["voucher_key"] for v in V if v["voucher_key"] not in seen}
        dup = len(V) - len(keep)
        V = [v for v in V if v["voucher_key"] in keep and not seen.add(v["voucher_key"])]
        L = [x for x in L if x["voucher_key"] in keep]; B = [x for x in B if x["voucher_key"] in keep]; I = [x for x in I if x["voucher_key"] in keep]
        _acc(allrows, ds, V, L, B, I, K); n += len(V)
        rec = {"from": a, "to": b, "file": fn, "vouchers": len(V), "duplicates_dropped": dup, "bytes": len(raw), "resumed": resumed}
        stats.append(rec)
        if not resumed:
            ck["windows"] = [w for w in ck["windows"] if (w["from"], w["to"]) != (a, b)] + [rec]; _jwrite(ckp, ck)
        if not resumed and (len(V) > max_v * 1.5 or len(raw) > max_b):
            shrink = max(1, _ndays(a, b) // 2)
    gaps = coverage_gaps([(s["from"], s["to"]) for s in stats], frm, to)
    if gaps: raise TallyError("Window coverage check failed: " + "; ".join(gaps), "Run the sync again; the windows are re-planned.")
    manifest.setdefault("windows", {})[ds] = {"basis": basis, "requests": len(stats), "split_after_timeout": splits,
                                              "resumed": sum(1 for s in stats if s["resumed"]), "vouchers": n,
                                              "largest_bytes": max((s["bytes"] for s in stats), default=0), "list": stats[-500:]}
    manifest.setdefault("window_mode", {})[ds] = f"{len(stats)} windows ({basis})"
    return n


# ---------------------------------------------------------------- changes-only daily sync (AlterID)
# Tally gives every voucher an AlterID that rises each time a voucher is created or edited. After the first full fetch the
# daily / on-demand sync asks only for vouchers with AlterID above the highest one already stored (usually a few dozen),
# plus a light list of every voucher (GUID, AlterID, date) to find deletions and anything the AlterID request missed.
# Anything unusual falls back to the full-history fetch for that run, and the monthly full sync stays the safety net:
#   * no stored AlterID yet (first fetch), or the company asked for a full re-fetch (state/sync_state.json next_fetch: full)
#   * Tally's highest AlterID is lower than the stored one (company restored from a backup / rewritten)
FETCH_STATE = "fetch_state.json"

class FullFetchNeeded(Exception): pass

def stored_sync_state(company):
    return _jread(os.path.join(company_dir(company), "state", "sync_state.json"), {})

def _last_months(frm, to, k=3):
    ms = list(months(frm, to)); return (ms[-k][0] if len(ms) >= k else frm), to

def index_due(cfg, company):
    mode = cfg.get("deletion_check", "daily")
    if mode == "off": return False
    if mode == "daily": return True
    last = _jread(os.path.join(company_dir(company), "state", FETCH_STATE), {}).get("last_index_at", "")
    try: age = (dt.datetime.now() - dt.datetime.fromisoformat(last)).days
    except Exception: return True
    return age >= (7 if mode == "weekly" else 1)

def fetch_index(cfg, company, frm, to, save, say=print):
    """Every voucher's GUID, AlterID and date (light). Windows when this Tally honours them, else the whole range plus the
    last three months (Educational can leave the latest months out of a long request). Returns (rows, info)."""
    cap = window_capability(cfg)
    wins = list(plan_windows(company, frm, to, cfg["window_max_vouchers"] * 5)[0]) if cap is True else [(frm, to), _last_months(frm, to)]
    rows, reqs, splits = {}, 0, 0
    while wins:
        a, b = wins.pop(0)
        r = voucher_index_req(company, a, b)
        try:
            raw, _ = post(r, cfg, timeout=cfg["window_timeout"])
        except TallyError as e:
            if "did not answer" not in str(e) or _ndays(a, b) <= 1: raise
            say(f"   voucher list {a}-{b}: slow - waiting for Tally, then splitting"); wait_until_free(cfg, say)
            wins[:0] = split_window(a, b); splits += 1; continue
        save(f"vindex_{a}_{b}.xml", raw, r); reqs += 1
        t = clean_xml(raw); check_body(t)
        for x in parse_voucher_index(t):
            if x["voucher_key"]: rows[x["voucher_key"]] = x
    return list(rows.values()), {"requests": reqs, "split_after_timeout": splits, "vouchers": len(rows),
                                 "max_alter_id": max((int(x["ALTERID"] or 0) for x in rows.values()), default=0)}

def fetch_changes(cfg, company, frm, to, since, folder, save, allrows, extra, manifest, say=print):
    """Vouchers created or edited after AlterID `since`; returns the number fetched. Raises FullFetchNeeded when unsafe."""
    info = {"mode": "changes_only", "since_alter_id": since, "index_complete": False}
    manifest["incremental"] = info
    idx = None
    if index_due(cfg, company):
        idx, ii = fetch_index(cfg, company, frm, to, save, say); info["index"] = ii
        if idx and ii["max_alter_id"] < since:
            raise FullFetchNeeded(f"Tally's highest AlterID ({ii['max_alter_id']}) is below the stored one ({since}): "
                                  "the company was restored or rewritten")
    xf = f"$AlterId > {since}"; seen = set(); ignored = 0
    def take(raw):
        nonlocal ignored
        t = clean_xml(raw); check_body(t)
        V, L, B, I, K = parse_voucher_report(t, extra["company_id"])
        ignored += sum(1 for v in V if (v.get("ALTERID") or "0").isdigit() and int(v["ALTERID"]) <= since)
        keep = {v["voucher_key"] for v in V if v["voucher_key"] not in seen}
        V = [v for v in V if v["voucher_key"] in keep and not seen.add(v["voucher_key"])]
        _acc(allrows, "vouchers", V, [x for x in L if x["voucher_key"] in keep], [x for x in B if x["voucher_key"] in keep],
             [x for x in I if x["voucher_key"] in keep], K)
    windowed = False
    for a, b in [(frm, to), _last_months(frm, to)]:          # 2nd request: Educational can drop the latest months
        r = voucher_report_req(company, a, b, extra_filter=xf)
        try:
            raw, _ = post(r, cfg, timeout=cfg["window_timeout"])
        except TallyError as e:
            if "did not answer" not in str(e): raise
            say("   changed vouchers: slow reply - waiting for Tally, then asking in date windows"); wait_until_free(cfg, say)
            sub = {"vouchers": [], "voucher_lines": [], "bill_allocations": [], "inventory_lines": [], "bank_allocations": []}
            if fetch_windowed(cfg, company, "vouchers", frm, to, xf, folder, save, sub, extra, manifest, say) is None: raise
            new = {v["voucher_key"] for v in sub["vouchers"]} - seen; seen |= new
            for k in allrows: allrows[k] += [x for x in sub.get(k, []) if x.get("voucher_key") in new]
            windowed = True; break
        save(f"changes_{a}_{b}.xml", raw, r); take(raw)
    healed = 0
    if idx is not None:
        miss = [x for x in idx if x["voucher_key"] not in seen and (x["ALTERID"] or "0").isdigit() and int(x["ALTERID"]) > since]
        for m in sorted({x["DATE"][:7] for x in miss if x["DATE"]}):          # ask again month by month
            y, mo = int(m[:4]), int(m[5:7]); nxt = dt.date(y + (mo == 12), mo % 12 + 1, 1)
            a, b = f"{y}{mo:02d}01", _ymd(nxt - dt.timedelta(days=1))
            r = voucher_report_req(company, a, b, extra_filter=xf); raw, _ = post(r, cfg, timeout=cfg["window_timeout"])
            save(f"changes_heal_{a}_{b}.xml", raw, r); n0 = len(seen); take(raw); healed += len(seen) - n0
        still = [x["voucher_key"] for x in miss if x["voucher_key"] not in seen]
        info.update(index_complete=not still, missed_after_recheck=len(still), rechecked=healed)
        stage = os.path.join(company_dir(company), "staging", manifest["run_id"]); os.makedirs(stage, exist_ok=True)
        write_csv(os.path.join(stage, "voucher_index.csv"), idx, {})
        _jwrite(os.path.join(company_dir(company), "state", FETCH_STATE), {"last_index_at": dt.datetime.now().isoformat(timespec="seconds"),
                                                                             "vouchers_in_tally": len(idx)})
    info.update(changed=len(seen), filter_ignored=ignored, windowed=windowed)
    manifest.setdefault("window_mode", {})["vouchers"] = f"changes only: AlterID > {since} ({len(seen)} vouchers)"
    return len(seen)

def _changes_or_full(cfg, company, frm, to, since, folder, save, allrows, extra, manifest):
    try:
        return fetch_changes(cfg, company, frm, to, since, folder, save, allrows, extra, manifest)
    except FullFetchNeeded as e:
        print(f"  {company}: full fetch this time - {e}")
        drop = {v["voucher_key"] for v in allrows["vouchers"] if v.get("dataset") == "vouchers"}   # nothing half-done is kept
        for k in allrows: allrows[k] = [x for x in allrows[k] if x.get("voucher_key") not in drop]
        manifest["incremental"] = {"mode": "full_history", "reason": str(e)}; manifest["full_reason"] = str(e)
        return None

def fetch(cfg, company, frm, to, datasets=None, run_type="on_demand", run_id=None, out_root=None):
    req_cfg = load_yaml(os.path.join(CFG, "data_requirements.yaml"))["datasets"]
    datasets = datasets or [k for k, v in req_cfg.items() if v.get("kind") in ("collection", "daybook", "order_collection")]
    resume = None if (run_id or out_root) else latest_resumable(company)   # a fetch that stopped part-way: continue it
    if resume:
        run_id, folder = resume[0], resume[1]; print(f"  Resuming the unfinished fetch {run_id} (finished windows are reused).")
    run_id = run_id or dt.datetime.now().strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:6]
    today = dt.date.today().isoformat()
    full = run_type in ("month_end", "full")
    if not resume:
        folder = out_root or os.path.join(company_dir(company), "raw", "month_end" if full else "daily",
                                          dt.date.today().strftime("%Y-%m") if full else today, run_id)
    stage = os.path.join(company_dir(company), "staging", run_id)
    os.makedirs(folder, exist_ok=True)
    manifest = {"run_id": run_id, "run_type": run_type, "company": company, "source": "TALLY_XML_LIVE",
                "host": f"{cfg['host']}:{cfg['port']}", "from": frm, "to": to,
                "started_at": dt.datetime.now().isoformat(timespec="seconds"), "files": [], "counts": {}, "errors": [],
                "not_available": {}}
    if resume:
        manifest["files"] = [f for f in (resume[2].get("files") or []) if os.path.exists(os.path.join(folder, f.get("file", "")))]
        manifest["resumed"] = {"first_started_at": resume[2].get("resumed", {}).get("first_started_at") or resume[2].get("started_at"),
                               "times": int(resume[2].get("resumed", {}).get("times", 0)) + 1}
    since = None                                   # changes-only sync: highest stored AlterID
    st_ = stored_sync_state(company)
    if run_type not in ("full", "month_end") and cfg.get("incremental", "changes_only") == "changes_only" and not out_root:
        if resume and (resume[2].get("incremental") or {}).get("since_alter_id"):
            since = int(resume[2]["incremental"]["since_alter_id"])
        elif not resume and st_.get("next_fetch") != "full":
            since = int(st_.get("voucher_alter_id") or 0) or None
        if st_.get("next_fetch") == "full": manifest["full_reason"] = st_.get("next_fetch_reason", "requested by the last commit")
    if any(req_cfg[d].get("kind") in ("daybook", "order_collection") for d in datasets if d in req_cfg):
        try:                                         # optional voucher fields this company's Tally gives (never fails the sync)
            import tally_capabilities as tcap
            before = tcap.stored(cfg, company)
            if tcap.due(cfg, company, run_type) and os.environ.get("FA_MODE", "") not in ("plan", "replay"):
                tcap.probe(sys.modules[__name__], cfg, company, to)
                if since and tcap.changed_since_last(cfg, company, before):   # no extra full fetch: older vouchers get them at the monthly full sync
                    manifest.setdefault("notes", []).append("new optional fields found in Tally: new and edited vouchers carry them from today, older ones from the next monthly full sync")
            _OPT[company] = tcap.selected(cfg, company); nf = tcap.not_fetched(cfg, company)
            manifest["optional_fields"] = {"fetched": sorted(t[2][2:].lower() for l in _OPT[company].values() for t in l), **nf}
            for k_ in ("not_maintained", "not_supported"):
                if nf[k_]: manifest["not_available"]["vouchers_" + k_] = nf[k_]
        except Exception as e_:
            _OPT[company] = {}; manifest.setdefault("notes", []).append(f"optional fields not checked: {str(e_)[:200]}")
    extra = {"company_id": safe_name(company), "sync_run_id": run_id,
             "extracted_at": dt.datetime.now().isoformat(timespec="seconds"), "source": "TALLY_XML_LIVE"}
    allrows = {"vouchers": [], "voucher_lines": [], "bill_allocations": [], "inventory_lines": [], "bank_allocations": []}

    def save(name, raw_bytes, req, status="200"):
        fp = os.path.join(folder, name)
        with open(fp, "wb") as f: f.write(raw_bytes)
        manifest["files"].append({"file": name, "bytes": len(raw_bytes), "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                                  "http_status": status, "request": req[:1500]})

    for ds in datasets:
        spec = req_cfg[ds]; kind = spec["kind"]; fields = spec.get("fields", [])
        try:
            if kind == "collection" and spec.get("chunk") == "fy":
                rows = []
                y0 = int(frm[:4]) if int(frm[4:6]) >= 4 else int(frm[:4]) - 1
                y1 = int(to[:4]) if int(to[4:6]) >= 4 else int(to[:4]) - 1
                for y in range(y0, y1 + 1):
                    a, b = max(f"{y}0401", frm), min(f"{y+1}0331", to)
                    r = collection_req("FA_" + ds, spec["tally_type"], fields, company, a, b)
                    raw, _ = post(r, cfg); save(f"{ds}_FY{y}-{str(y+1)[2:]}.xml", raw, r)
                    t = clean_xml(raw); check_body(t)
                    for x in parse_collection(t, spec["tally_type"], fields):
                        x["fy"], x["period_from"], x["period_to"] = f"FY{y}-{str(y+1)[2:]}", a, b; rows.append(x)
                manifest["counts"][ds] = write_csv(os.path.join(stage, f"{ds}.csv"), rows, extra)
            elif kind == "collection":
                r = collection_req("FA_" + ds, spec["tally_type"], fields, company,
                                   frm if spec.get("period") else None, to if spec.get("period") else None)
                raw, tries = post(r, cfg); save(f"{ds}.xml", raw, r)
                t = clean_xml(raw); check_body(t)
                rows = parse_collection(t, spec["tally_type"], fields)
                if ds == "stock_items":                          # price levels, when the company keeps them
                    try:
                        pl = parse_price_lists(t)
                        manifest["counts"]["price_lists"] = write_csv(os.path.join(stage, "price_lists.csv"), pl, extra)
                        if not pl: manifest["not_available"].setdefault("stock_items", []).append("PRICE LEVELS")
                    except Exception as e_: manifest.setdefault("notes", []).append(f"price lists not read: {e_}")
                for f in [x for x in fields if not x.endswith(".*")]:   # record fields this Tally never returns
                    if rows and all(not x.get(f) for x in rows):
                        manifest["not_available"].setdefault(ds, []).append(f)
                manifest["counts"][ds] = write_csv(os.path.join(stage, f"{ds}.csv"), rows, extra)
            elif kind == "daybook" and since and spec.get("chunk") == "auto" and \
                    _changes_or_full(cfg, company, frm, to, since, folder, save, allrows, extra, manifest) is not None:
                manifest["counts"][ds] = manifest["incremental"]["changed"]
            elif kind in ("daybook", "order_collection") and spec.get("chunk") == "auto" and \
                    fetch_windowed(cfg, company, ds, frm, to, None if kind == "daybook" else ORDER_FILTER, folder, save, allrows, extra, manifest) is not None:
                manifest["counts"][ds] = manifest["windows"][ds]["vouchers"]
            elif kind in ("daybook", "order_collection"):
                n = 0
                seen = set()
                if spec.get("chunk") in ("full", "auto"):
                    # full range + the last 3 calendar months separately (some TallyPrime editions drop the latest months
                    # from a long-range request); results are merged by GUID below.
                    rs = list(months(frm, to))[-3][0] if len(list(months(frm, to))) >= 3 else frm
                    windows = [(frm, to), (rs, to)]       # 2nd window: last ~3 months up to today (verified to return every day)
                else:
                    windows = list(months(frm, to))
                for a, b in windows:
                    if kind == "daybook":
                        r = voucher_report_req(company, a, b)
                    else:
                        r = voucher_report_req(company, a, b, extra_filter="$$IsSalesOrder:$VoucherTypeName OR $$IsPurcOrder:$VoucherTypeName")
                    try:
                        raw, _ = post(r, cfg, timeout=600)
                    except TallyError as te:
                        if "did not answer" in str(te): raise
                        # split the month in halves if it timed out
                        mid = (dt.datetime.strptime(a, "%Y%m%d") + dt.timedelta(days=14)).strftime("%Y%m%d")
                        parts = [(a, mid), ((dt.datetime.strptime(mid, "%Y%m%d") + dt.timedelta(days=1)).strftime("%Y%m%d"), b)]
                        raw = b""
                        for pa, pb in parts:
                            rr = voucher_report_req(company, pa, pb) if kind == "daybook" else r
                            x, _ = post(rr, cfg, timeout=cfg["timeout"] * 3); save(f"{ds}_{pa}_{pb}.xml", x, rr)
                            V, L, B, I, K = parse_voucher_report(clean_xml(x), extra["company_id"])
                            _acc(allrows, ds, V, L, B, I, K); n += len(V)
                        continue
                    save(f"{ds}_{a}_{b}.xml", raw, r)
                    t = clean_xml(raw); check_body(t)
                    V, L, B, I, K = parse_voucher_report(t, extra["company_id"])
                    # de-duplicate by GUID (some TallyPrime editions return vouchers outside the requested window)
                    keep = {v["voucher_key"] for v in V if v["voucher_key"] not in seen}
                    V = [v for v in V if v["voucher_key"] in keep and not seen.add(v["voucher_key"])]
                    L = [x for x in L if x["voucher_key"] in keep]; B = [x for x in B if x["voucher_key"] in keep]
                    I = [x for x in I if x["voucher_key"] in keep]
                    _acc(allrows, ds, V, L, B, I, K); n += len(V)
                manifest["counts"][ds] = n
        except (TallyError, ET.ParseError) as e:
            if spec.get("optional") and "did not answer" not in str(e):     # optional master (cost centres, godowns...): note it, never degrade the sync
                manifest.setdefault("optional_missing", {})[ds] = str(e)[:200]
                print(f"  - {ds}: not available in this Tally/company ({str(e)[:120]}) - skipped")
                continue
            fix = getattr(e, "fix", "") or "Tally returned malformed XML; the raw file is saved for review."
            manifest["errors"].append({"dataset": ds, "error": str(e), "fix": fix})
            if "did not answer" in str(e):
                print("  Stopping this company's fetch: Tally is busy. Already-saved datasets are kept.")
                log_failure(company, "fetch", ds, locals().get("r", ""), "", f"{e} | FIX: {fix}")
                break
            log_failure(company, "fetch", ds, locals().get("r", ""), locals().get("t", ""), f"{e} | FIX: {fix}")
            print(f"  ! {ds}: {e}\n    FIX: {fix}")
    for k, rows in allrows.items():
        if rows or k == "vouchers":
            manifest["counts"]["rows_" + k] = write_csv(os.path.join(stage, f"{k}.csv"), rows, extra)
    manifest["finished_at"] = dt.datetime.now().isoformat(timespec="seconds")
    manifest["staging"] = os.path.relpath(stage, ROOT)
    if "vouchers" in datasets and (manifest.get("incremental") or {}).get("mode") != "changes_only" and "vouchers" in manifest["counts"]:
        manifest["vouchers_complete"] = True        # the whole history was fetched: the commit may mark missing vouchers deleted
    win_ds = [ds for ds in datasets if req_cfg[ds].get("chunk") == "auto" and req_cfg[ds]["kind"] in ("daybook", "order_collection")]
    unfinished = [ds for ds in win_ds if ds not in manifest["counts"] and any(e.get("dataset") == ds for e in manifest["errors"])]
    if unfinished and any(os.path.exists(os.path.join(folder, f"checkpoint_{ds}.json")) for ds in unfinished):
        manifest["status"] = "INCOMPLETE"; manifest["resumable"] = True     # never committed; the next fetch resumes it
    else:
        manifest["status"] = "SUCCESS" if not manifest["errors"] else ("PARTIAL" if manifest["counts"] else "FAILED")
        manifest["resumable"] = False
    with open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8") as f: json.dump(manifest, f, indent=2)
    with open(os.path.join(stage, "manifest.json"), "w", encoding="utf-8") as f: json.dump(manifest, f, indent=2)
    print(f"  {company}: {manifest['status']} - " + ", ".join(f"{k}={v}" for k, v in manifest["counts"].items()))
    return manifest

def _acc(allrows, ds, V, L, B, I, K):
    tag = "order" if ds == "orders" else ""
    for v in V: v["dataset"] = ds
    allrows["vouchers"] += V; allrows["voucher_lines"] += L; allrows["bill_allocations"] += B
    allrows["inventory_lines"] += I; allrows["bank_allocations"] += K

def cmd_doctor(cfg):
    print(f"Tally connector doctor - target {cfg['host']}:{cfg['port']}")
    ok = True
    s = socket.socket(); s.settimeout(3)
    try:
        s.connect((cfg["host"], cfg["port"])); print("  PASS port is open")
    except OSError as e:
        print(f"  FAIL port {cfg['port']} is closed ({e})\n    FIX: Open TallyPrime. F1 > Settings > Connectivity > Client/Server "
              f"configuration > 'TallyPrime acts as' = Server or Both, Port = {cfg['port']}. Restart Tally after changing.")
        return False
    finally: s.close()
    try:
        cos = cmd_companies(cfg, quiet=True); print(f"  PASS HTTP responds; {len(cos)} company(ies) open")
        if not cos:
            print("  FAIL no company is open\n    FIX: open (load) the company in TallyPrime."); return False
    except TallyError as e:
        print(f"  FAIL {e}\n    FIX: {e.fix}"); return False
    co = cos[0]["NAME"]
    today = dt.date.today()
    frm = (today.replace(day=1) - dt.timedelta(days=1)).replace(day=1).strftime("%Y%m%d"); to = today.strftime("%Y%m%d")
    req_cfg = load_yaml(os.path.join(CFG, "data_requirements.yaml"))["datasets"]
    for ds, spec in req_cfg.items():
        if spec.get("kind") not in ("collection", "daybook"): continue
        try:
            r = (collection_req("FA_" + ds, spec["tally_type"], spec["fields"][:6], co) if spec["kind"] == "collection"
                 else voucher_report_req(co, frm, to))
            raw, _ = post(r, cfg, timeout=60); t = clean_xml(raw); check_body(t); ET.fromstring(t)
            extra_info = ""
            if spec["kind"] == "daybook":
                V = parse_voucher_report(t, "x")[0]
                ds_dates = sorted({v["DATE"] for v in V})
                extra_info = f"; {len(V)} vouchers, dates {ds_dates[:1]}..{ds_dates[-1:]}" if V else "; 0 vouchers this month"
                open(os.path.join(ROOT, "logs", "doctor_voucher_probe.xml"), "wb").write(raw)
                if V and (ds_dates[0] < f"{frm[:4]}-{frm[4:6]}-{frm[6:]}" or ds_dates[-1] > f"{to[:4]}-{to[4:6]}-{to[6:]}"):
                    ok = False; print(f"  FAIL vouchers: dates outside the requested window {frm}-{to}{extra_info}"); continue
            print(f"  PASS {ds}: {len(raw):,} bytes{extra_info}")
        except Exception as e:
            ok = False; print(f"  FAIL {ds}: {e}\n    FIX: {getattr(e, 'fix', '') or 'see sync/failures.csv'}")
    if os.environ.get("FA_PROBE"):
        print("  Probing voucher request styles ...")
        probe_vouchers(cfg, co)
    print("RESULT:", "ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED")
    return ok

def tieout(stage_dir):
    """Checks a fetch is internally consistent: Dr = Cr per voucher and per ledger closing balances net to zero."""
    res = {}
    def rd(n):
        p = os.path.join(stage_dir, n)
        return list(csv.DictReader(open(p, encoding="utf-8"))) if os.path.exists(p) else []
    V = rd("vouchers.csv"); led = rd("ledgers.csv")
    bad = [v for v in V if v.get("ISCANCELLED") != "Yes" and abs(float(v["total_debit"] or 0) - float(v["total_credit"] or 0)) > 1]
    res["voucher_dr_equals_cr"] = ("PASS" if not bad else "FAIL", f"{len(bad)} unbalanced of {len(V)}")
    if led:
        tot = sum(num(x.get("CLOSINGBALANCE")) for x in led)
        res["trial_balance_nets_to_zero"] = ("PASS" if abs(tot) < 1 else "CHECK", f"net {tot:,.2f} (non-zero = opening difference or closing stock)")
    return res

def cmd_selftest(cfg):
    if not cmd_doctor(cfg): return False
    co = cmd_companies(cfg, quiet=True)[0]["NAME"]
    today = dt.date.today(); frm = today.replace(day=1).strftime("%Y%m%d")
    m = fetch(cfg, co, frm, today.strftime("%Y%m%d"), ["ledgers", "vouchers"], run_type="on_demand")
    for k, (st, note) in tieout(os.path.join(ROOT, m["staging"])).items(): print(f"  {st} {k}: {note}")
    return m["status"] != "FAILED"

def default_range(cfg, books_from):
    today = dt.date.today()
    fy_start = dt.date(today.year if today.month >= 4 else today.year - 1, 4, 1)
    frm = cfg["default_from"] or dt.date(fy_start.year - 1, 4, 1).strftime("%Y%m%d")
    if books_from and books_from > frm: frm = books_from
    return frm, today.strftime("%Y%m%d")

def cmd_fetch_all(cfg, frm=None, to=None, run_type="daily"):
    s = cfg["all"]; wanted = None
    cp = os.path.join(CFG, "companies.yaml")
    if os.path.exists(cp):
        cy = load_yaml(cp) or {}
        wanted = [c["tally_name"] if isinstance(c, dict) else c for c in (cy.get("companies") or []) if (not isinstance(c, dict)) or c.get("enabled", True) is not False]
        if not wanted:                                    # new install: list the companies, fetch nothing until one is chosen
            cmd_companies(cfg)
            print("No company chosen yet (config/companies.yaml is empty): nothing was fetched. Tell Claude which company to set up.")
            return []
        cfrom = {c["tally_name"]: str(c.get("from") or "") for c in (cy.get("companies") or []) if isinstance(c, dict)}
    else: cfrom = {}
    cos = cmd_companies(cfg)
    results = []
    for c in cos:
        if wanted and c["NAME"] not in wanted: continue
        bf = (c.get("BOOKSFROM") or "").replace("-", "")
        a, b = default_range(cfg, tdate(bf).replace("-", "") if bf else "")
        if cfrom.get(c["NAME"]): a = cfrom[c["NAME"]]
        try:
            results.append(fetch(cfg, c["NAME"], frm or a, to or b, run_type=run_type))
        except Exception as e:   # one company failing never stops the others
            log_failure(c["NAME"], "fetch-all", "*", "", "", str(e)); print(f"  ! {c['NAME']}: {e}")
    return results

def cmd_ingest_inbox(cfg):
    """Fallback 2: Day Book / master XML exported manually from Tally into inbox/<Company>/*.xml"""
    inbox = os.path.join(ROOT, "inbox")
    req_cfg = load_yaml(os.path.join(CFG, "data_requirements.yaml"))["datasets"]
    for co in sorted(os.listdir(inbox)) if os.path.isdir(inbox) else []:
        d = os.path.join(inbox, co)
        if not os.path.isdir(d): continue
        run_id = dt.datetime.now().strftime("%Y%m%dT%H%M%S") + "_inbox"
        stage = os.path.join(company_dir(co), "staging", run_id)
        extra = {"company_id": safe_name(co), "sync_run_id": run_id,
                 "extracted_at": dt.datetime.now().isoformat(timespec="seconds"), "source": "TALLY_EXPORT"}
        acc = {"vouchers": [], "voucher_lines": [], "bill_allocations": [], "inventory_lines": [], "bank_allocations": []}
        counts = {}
        for fn in sorted(os.listdir(d)):
            if not fn.lower().endswith(".xml"): continue
            t = clean_xml(open(os.path.join(d, fn), "rb").read())
            if "<VOUCHER" in t:
                V, L, B, I, K = parse_vouchers(t, extra["company_id"], req_cfg["vouchers"]["fields"])
                _acc(acc, "vouchers", V, L, B, I, K)
            for ds in ("ledgers", "groups", "stock_items"):
                tt = req_cfg[ds]["tally_type"].upper()
                if f"<{tt} " in t or f"<{tt}>" in t:
                    counts[ds] = write_csv(os.path.join(stage, f"{ds}.csv"), parse_collection(t, tt, req_cfg[ds]["fields"]), extra)
        for k, rows in acc.items(): counts[k] = write_csv(os.path.join(stage, f"{k}.csv"), rows, extra)
        json.dump({"run_id": run_id, "company": co, "source": "TALLY_EXPORT", "counts": counts, "status": "SUCCESS",
                   "staging": os.path.relpath(stage, ROOT), "errors": [], "run_type": "on_demand"},
                  open(os.path.join(stage, "manifest.json"), "w"), indent=2)
        print(f"  {co}: ingested {counts}")

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    for c in ("doctor", "companies", "selftest", "ingest-inbox"): sub.add_parser(c)
    f = sub.add_parser("fetch"); f.add_argument("--company", required=True); f.add_argument("--from", dest="frm", required=True)
    f.add_argument("--to", required=True); f.add_argument("--datasets", nargs="*"); f.add_argument("--run-type", default="on_demand")
    fa = sub.add_parser("fetch-all"); fa.add_argument("--from", dest="frm"); fa.add_argument("--to"); fa.add_argument("--run-type", default="daily")
    a = ap.parse_args(); cfg = settings()
    try:
        if a.cmd == "doctor": sys.exit(0 if cmd_doctor(cfg) else 1)
        elif a.cmd == "companies": cmd_companies(cfg)
        elif a.cmd == "fetch": fetch(cfg, a.company, a.frm, a.to, a.datasets, a.run_type)
        elif a.cmd == "fetch-all": cmd_fetch_all(cfg, a.frm, a.to, a.run_type)
        elif a.cmd == "selftest": sys.exit(0 if cmd_selftest(cfg) else 1)
        elif a.cmd == "ingest-inbox": cmd_ingest_inbox(cfg)
        else: ap.print_help()
    except TallyError as e:
        print(f"FAILED: {e}\nFIX: {e.fix}"); log_failure("_GLOBAL", a.cmd or "", "", "", "", f"{e} | {e.fix}"); sys.exit(2)

if __name__ == "__main__":
    main()
