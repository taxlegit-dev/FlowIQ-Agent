#!/usr/bin/env python3
"""
tally_capabilities.py - which OPTIONAL voucher fields this Tally (and this company) can give us.

Every company keeps its books differently: some use orders and receipt notes, godowns, e-invoicing or e-way bills, others
use none of them; field names also differ between TallyPrime releases. So the connector never assumes a field exists.
It asks Tally once (a small, read-only request on a recent date window) for every candidate expression below, and remembers
the answer per Tally + company in logs/tally_capabilities.json:
    available       Tally returned values for it in this company   -> fetched on every sync
    not_maintained  Tally accepted it but this company has no values -> not fetched; shown as "not maintained in Tally"
    not_supported   Tally rejected the expression                    -> not fetched; shown as "not available in this Tally"
The probe is repeated on every full (monthly) sync and when the answer is older than 31 days, so a company that starts
using orders or e-invoicing is picked up automatically. Any failure here only means "base fields only": a sync never
fails because of an optional field.

Standard library only (runs on the Tally PC inside agent.py). Read-only: requests go through tally_connector.post(),
which blocks anything that is not an Export.
"""
import datetime as dt, json, os

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
CAPS = os.path.join(ROOT, "logs", "tally_capabilities.json")
MAX_AGE_DAYS = 31
MAX_ISOLATE_REQUESTS = 12     # at most this many small requests to find expressions a Tally rejects; the rest wait for next month

# logical field -> (level, output column, [candidate TDL expressions, tried in order], kind)
# level: V = voucher header, L = ledger line, I = inventory line. Output column = CSV column name in the staging tables.
# kind "flag": Yes/No fields - only "Yes" counts as a value (an unknown boolean reads as "No").
def _bf(m): return f"$$CollectionField:${m}:First:BatchAllocations"
CANDIDATES = {
    # e-invoice / e-way bill (sales side; also on purchases when the supplier's IRN is recorded)
    "irn":              ("V", "irn",              ["$IRN", "$IRNNo"], "text"),
    "irn_ack_no":       ("V", "irn_ack_no",       ["$IRNAckNo"], "text"),
    "irn_ack_date":     ("V", "irn_ack_date",     ["$IRNAckDate"], "date"),
    "eway_bill_no":     ("V", "eway_bill_no",     ["$$CollectionField:$BillNumber:First:EWayBillDetails", "$EWayBillNo"], "text"),
    "eway_bill_date":   ("V", "eway_bill_date",   ["$$CollectionField:$BillDate:First:EWayBillDetails"], "date"),
    # order references typed on the invoice (customer PO / our PO), delivery / receipt notes
    "order_ref_no":     ("V", "order_ref_no",     ["$$CollectionField:$BasicPurchaseOrderNo:First:InvoiceOrderList", "$BasicPurchaseOrderNo"], "text"),
    "order_ref_date":   ("V", "order_ref_date",   ["$$CollectionField:$BasicOrderDate:First:InvoiceOrderList", "$BasicOrderDate"], "date"),
    "delivery_note_no": ("V", "delivery_note_no", ["$$CollectionField:$BasicShipDeliveryNote:First:InvoiceDelNotes", "$BasicShipDeliveryNote"], "text"),
    "dispatch_doc_no":  ("V", "dispatch_doc_no",  ["$BasicShipDocumentNo"], "text"),
    "due_date_terms":   ("V", "due_date_terms",   ["$BasicDueDateOfPymt"], "text"),
    # GST on the voucher
    "party_gst_reg_type": ("V", "party_gst_reg_type", ["$GSTRegistrationType"], "text"),
    "party_state":      ("V", "party_state",      ["$StateName"], "text"),
    "company_gstin":    ("V", "company_gstin",    ["$CmpGSTIN"], "text"),
    "company_gst_state": ("V", "company_gst_state", ["$CmpGSTState"], "text"),
    "reverse_charge":   ("V", "reverse_charge",   ["$$String:$IsReverseChargeApplicable", "$$String:$IsGSTReverseChargeApplicable"], "flag"),
    "gst_nature":       ("V", "gst_nature",       ["$GSTNatureOfReturn", "$VchGSTClass"], "text"),
    # inventory lines: godown / order / receipt-note tracking, HSN and GST rate
    "godown":           ("I", "godown",           [_bf("GodownName")], "text"),
    "batch":            ("I", "batch",            [_bf("BatchName")], "text"),
    "order_no":         ("I", "order_no",         [_bf("OrderNo")], "text"),
    "order_due":        ("I", "order_due",        [_bf("OrderDueDate")], "date"),
    "tracking_no":      ("I", "tracking_no",      [_bf("TrackingNumber")], "text"),
    "hsn":              ("I", "hsn",              ["$GSTHSNName", "$HSNCode:StockItem:$StockItemName"], "text"),
    "gst_rate":         ("I", "gst_rate",         ["$GSTRate", "$$CollectionField:$GSTRate:Last:RateDetails"], "number"),
    # ledger lines: GST rate / class typed on the line
    "line_gst_class":   ("L", "line_gst_class",   ["$GSTClass"], "text"),
    # UC6-UC8 data inventory: ship-to party (customer invoice validation) and cost categories on lines
    "consignee_gstin":  ("V", "consignee_gstin",  ["$ConsigneeGSTIN"], "text"),
    "consignee_state":  ("V", "consignee_state",  ["$ConsigneeStateName"], "text"),
    "cost_category":    ("L", "cost_category",    ["$$CollectionField:$Category:First:CategoryAllocations"], "text"),
}

PLACEHOLDERS = {"", "0", "no", "not applicable", "any", "end of list", "n/a", "na", "-", "none", "unknown"}
def _is_value(v, kind):
    v = (v or "").strip().lower()
    return v == "yes" if kind == "flag" else v not in PLACEHOLDERS

def _key(cfg, company): return f"{cfg['host']}:{cfg['port']}|{company}"

def _jread(p, d):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return d

def _jwrite(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True); tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(o, f, indent=1)
    os.replace(tmp, p)

def stored(cfg, company):
    return (_jread(CAPS, {}).get(_key(cfg, company)) or {})

def selected(cfg, company):
    """Fields the slim voucher report should add for this company: {"V": [(name, expr, tag)], "L": [...], "I": [...]}"""
    out = {"V": [], "L": [], "I": []}
    for lf, rec in (stored(cfg, company).get("fields") or {}).items():
        if rec.get("status") == "available" and lf in CANDIDATES:
            lvl, col, _, _ = CANDIDATES[lf]
            out[lvl].append((f"FX_{col}", rec["expr"], f"{lvl}_{col.upper()}"))
    return out

def not_fetched(cfg, company):
    """{"not_maintained": [...], "not_supported": [...]} for the manifest / data health."""
    out = {"not_maintained": [], "not_supported": []}
    for lf, rec in (stored(cfg, company).get("fields") or {}).items():
        if rec.get("status") in out: out[rec["status"]].append(lf)
    return out

def due(cfg, company, run_type):
    rec = stored(cfg, company)
    if not rec.get("probed_at"): return True
    if run_type in ("full", "month_end"): return True
    try: age = (dt.datetime.now() - dt.datetime.fromisoformat(rec["probed_at"])).days
    except Exception: return True
    return age >= MAX_AGE_DAYS

def _windows(to):
    """Recent windows to probe, smallest first (stop at the first one with enough vouchers)."""
    end = dt.datetime.strptime(to, "%Y%m%d").date()
    for days in (31, 92, 366):
        yield (end - dt.timedelta(days=days - 1)).strftime("%Y%m%d"), end.strftime("%Y%m%d")

def _run(tc, cfg, company, frm, to, cands):
    """One request with the given candidates. Returns (vouchers, {tag: [values]}) or raises."""
    opt = {"V": [], "L": [], "I": []}
    for i, (lf, j, expr) in enumerate(cands):
        lvl = CANDIDATES[lf][0]; opt[lvl].append((f"FP{i}", expr, f"{lvl}_P{i}"))
    r = tc.voucher_report_req(company, frm, to, opt=opt)
    raw, _ = tc.post(r, cfg, timeout=cfg.get("window_timeout") or 180)
    t = tc.clean_xml(raw); tc.check_body(t)
    import xml.etree.ElementTree as ET
    root = ET.fromstring(t); vals = {}; nv = 0
    for el in root.iter():
        if el.tag == "V_GUID": nv += 1
        elif el.tag in ("V_BASETYPE", "V_GSTIN", "V_POS", "V_INVOICE", "I_ITEM"):
            vals.setdefault(el.tag, []).append((el.text or "").strip())
        elif len(el.tag) > 3 and el.tag[1:3] == "_P" and el.tag[3:].isdigit():
            vals.setdefault(el.tag, []).append((el.text or "").strip())
    return nv, vals

def probe(tc, cfg, company, to=None, say=print):
    """Ask Tally for every candidate on a recent window; store and return the result. Never raises."""
    to = to or dt.date.today().strftime("%Y%m%d")
    cands = [(lf, j, e) for lf, (_, _, exprs, _) in CANDIDATES.items() for j, e in enumerate(exprs)]
    result = {"probed_at": dt.datetime.now().isoformat(timespec="seconds"), "fields": {}, "window": "", "vouchers_seen": 0}
    try:
        nv, vals, bad = 0, {}, set()
        for frm, to_ in _windows(to):
            try:
                nv, vals = _run(tc, cfg, company, frm, to_, cands)
            except Exception as e:                      # one expression broke the request: find it by halving
                if "did not answer" in str(e): raise
                nv, vals, bad = _isolate(tc, cfg, company, frm, to_, cands, say)
                result["window"] = f"{frm}-{to_}"; result["vouchers_seen"] = nv; result["isolated"] = True
                break
            result["window"] = f"{frm}-{to_}"; result["vouchers_seen"] = nv
            bt = vals.get("V_BASETYPE", [])
            result["voucher_types_seen"] = {k: bt.count(k) for k in sorted(set(bt))}
            result["base_fields_filled"] = {"party_gstin": sum(1 for x in vals.get("V_GSTIN", []) if x),
                                            "place_of_supply": sum(1 for x in vals.get("V_POS", []) if x),
                                            "inventory_lines": len(vals.get("I_ITEM", []))}
            n_inv = sum(1 for x in vals.get("V_INVOICE", []) if x.lower() == "yes")
            if nv >= 25 and n_inv >= 10: break
        for lf, (lvl, col, exprs, kind) in CANDIDATES.items():
            rec = {"status": "not_maintained", "expr": exprs[0], "filled": 0, "level": lvl, "column": col}
            tried_ok = False
            for j, e in enumerate(exprs):
                i = cands.index((lf, j, e))
                if i in bad: continue
                tried_ok = True
                vs = vals.get(f"{lvl}_P{i}", [])
                good = [v for v in vs if _is_value(v, kind)]
                if good:
                    rec.update(status="available", expr=e, filled=len(good), samples=sorted(set(good))[:3]); break
                ph = sorted({v for v in vs if v.strip()} - set(good))
                if ph: rec.setdefault("placeholders_seen", ph[:3])
            if not tried_ok: rec["status"] = "not_supported"
            result["fields"][lf] = rec
    except Exception as e:
        result["error"] = str(e)[:300]
        if "did not answer" in str(e):                          # Tally is still busy with the probe: let it finish first
            try: tc.wait_until_free(cfg, say)
            except Exception: pass
        say(f"  Optional-field check skipped ({e}); base fields only this time.")
        old = stored(cfg, company)
        if old.get("fields"): return old                  # keep the last good answer
    allc = _jread(CAPS, {}); allc[_key(cfg, company)] = result; _jwrite(CAPS, allc)
    av = [k for k, r in result["fields"].items() if r["status"] == "available"]
    say(f"  Optional fields in this company's Tally: {', '.join(av) if av else 'none'} "
        f"({result['vouchers_seen']} vouchers checked, {result['window']}).")
    return result

def _isolate(tc, cfg, company, frm, to, cands, say):
    """Binary split to find expressions this Tally rejects. At most ~2*log2(n) small requests."""
    bad, vals, nv = set(), {}, 0; budget = [MAX_ISOLATE_REQUESTS]
    def go(idx):
        nonlocal nv
        if not idx: return
        if budget[0] <= 0: bad.update(idx); return            # not checked this time (treated as unavailable, re-checked next month)
        budget[0] -= 1
        try:
            n, v = _run(tc, cfg, company, frm, to, [cands[i] for i in idx])
            nv = max(nv, n)
            # remap local tags (P0..) back to global indices
            for k, i in enumerate(idx):
                lvl = CANDIDATES[cands[i][0]][0]; vals[f"{lvl}_P{i}"] = v.get(f"{lvl}_P{k}", [])
        except Exception as e:
            if "did not answer" in str(e): raise
            if len(idx) == 1: bad.add(idx[0]); return
            h = len(idx) // 2; go(idx[:h]); go(idx[h:])
    go(list(range(len(cands))))
    if bad: say(f"  {len(bad)} optional field(s) not available in this Tally version.")
    return nv, vals, bad

def changed_since_last(cfg, company, before):
    """True when this probe added fields that were not fetched before (then older vouchers need one full re-fetch)."""
    now_av = {k for k, r in (stored(cfg, company).get("fields") or {}).items() if r.get("status") == "available"}
    was = {k for k, r in (before.get("fields") or {}).items() if r.get("status") == "available"}
    return bool(now_av - was)
