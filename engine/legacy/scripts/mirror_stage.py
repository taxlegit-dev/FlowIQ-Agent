#!/usr/bin/env python3
"""
mirror_stage.py - feeds the processing pipeline from the universal Tally copy (scripts/tally_mirror.py).

Tally is read ONCE: tally_mirror keeps companies/<company>/mirror/ complete and current (changes only), and this module
writes, from that copy, a staging snapshot in exactly the format the classic connector produced
(companies/<company>/staging/<run>/vouchers.csv, voucher_lines.csv, bill_allocations.csv, inventory_lines.csv,
bank_allocations.csv, ledgers.csv, groups.csv, stock_items.csv, voucher_types.csv, company.csv, manifest.json).
detect_changes.commit() then works unchanged, so UC1-UC5, the dashboard and the MIS keep their logic; everything else
Tally holds stays available in mirror/ for any new use case.

Standard library only (runs inside agent.py on the Tally PC). Read-only towards Tally.
Usage: python scripts/mirror_stage.py --company "<Tally company name>" [--mode auto|full|incremental]   (mirror + stage)
"""
import argparse, csv, datetime as dt, glob, gzip, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import tally_connector as tc
import tally_mirror as tm

ORDER_BASES = {"Purchase Order", "Sales Order"}
# voucher types that move stock or record an order but post nothing to the books (Tally gives them party lines for display only)
NON_POSTING = ORDER_BASES | {"Delivery Note", "Receipt Note", "Rejections In", "Rejections Out", "Physical Stock",
                             "Material In", "Material Out", "Job Work In Order", "Job Work Out Order"}


def _num(x):
    try: return float(str(x).replace(",", "").split()[0])
    except Exception: return 0.0


def _d(s):
    """Tally dates: YYYYMMDD, or the display form Tally uses for due dates ('5-Jul-26', '05-Jul-2026')."""
    s = str(s or "").strip()
    if len(s) == 8 and s.isdigit(): return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    for fmt in ("%d-%b-%y", "%d-%b-%Y"):
        try: return dt.datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError: pass
    return ""


def _s(v):
    if isinstance(v, list): return " | ".join(str(x) for x in v if not isinstance(x, (dict, list)))
    return "" if isinstance(v, dict) else str(v or "")


def _find(o, tag):
    """First non-empty value of <tag> anywhere inside a nested object (sub-lists included)."""
    if isinstance(o, dict):
        v = o.get(tag)
        if v not in (None, "") and not isinstance(v, (dict, list)): return str(v)
        for x in o.values():
            r = _find(x, tag)
            if r: return r
    elif isinstance(o, list):
        for x in o:
            r = _find(x, tag)
            if r: return r
    return ""


ALT = {"PARTYGSTIN": ["GSTIN", "PARTYGSTIN"], "LEDSTATENAME": ["STATE", "STATENAME"], "ADDRESS": ["ADDRESS"], "IFSCODE": ["IFSCODE", "IFSCCODE"],
       "ACCOUNTNUMBER": ["ACCOUNTNUMBER"], "BANKNAME": ["BANKNAME"], "GSTREGISTRATIONTYPE": ["GSTREGISTRATIONTYPE"],
       "HSNCODE": ["HSNCODE", "HSN"], "GSTDUTYHEAD": ["GSTDUTYHEAD"], "GSTREGISTRATIONNUMBER": ["GSTREGISTRATIONNUMBER", "GSTIN"]}


def master_row(o, fields):
    """Same columns the classic connector wrote for a master (flat_master), taken from the full object."""
    row = {}
    for f in [x for x in fields if not x.endswith(".*")]:
        v = o.get(f)
        row[f] = _s(v) if v is not None else ""
        if not row[f] and f in ALT:
            for t in ALT[f]:
                row[f] = _find(o, t)
                if row[f]: break
    row["NAME"] = row.get("NAME") or o.get("@NAME") or ""
    for k, v in o.items():                          # every other plain field this company keeps, whatever Tally calls it
        if k not in row and not k.startswith(("@", "_")) and isinstance(v, (str, int, float)) and str(v).strip():
            row[k] = str(v)
    return row


def write(path, rows, extra, cols=None):
    cols = cols or []
    seen = set(cols)
    for r in rows:
        for c in r:
            if c not in seen: seen.add(c); cols.append(c)
    for c in extra:
        if c not in seen: cols.append(c)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols); w.writeheader()
        for r in rows: w.writerow({**r, **extra})
    return len(rows)


def read_jsonl(p):
    with gzip.open(p, "rt", encoding="utf-8") as f:
        for line in f: yield json.loads(line)


def _cost_centres(key, seq, e):
    """Cost-centre split of one ledger line (Tally: CATEGORYALLOCATIONS > COSTCENTREALLOCATIONS)."""
    out = []
    for cat in e.get("CATEGORYALLOCATIONS") or []:
        for j, c in enumerate(cat.get("COSTCENTREALLOCATIONS") or [], 1):
            if c.get("NAME"):
                out.append({"voucher_key": key, "line_seq": seq, "cc_seq": len(out) + 1, "ledger": e.get("LEDGERNAME", ""),
                            "category": _s(cat.get("CATEGORY")), "cost_centre": _s(c.get("NAME")), "amount": _num(c.get("AMOUNT"))})
    return out


def _walk(o, path=""):
    """(path, dict, parent dicts) for every object nested in a master, at any depth."""
    stack = [(o, path, [])]
    while stack:
        d, p, parents = stack.pop()
        yield p, d, parents
        for k, v in d.items():
            for x in (v if isinstance(v, list) else [v] if isinstance(v, dict) else []):
                if isinstance(x, dict): stack.append((x, f"{p}.{k}" if p else k, parents + [d]))


def _qty(v):
    q, _ = tc.qty_unit(_s(v))
    return q or 0.0


def _days(v):
    m = [t for t in _s(v).replace(",", " ").split() if t.replace(".", "", 1).isdigit()]
    return int(float(m[0])) if m else 0


def registers(M):
    """Registers the use cases otherwise ask the owner for, built from what this company keeps in Tally. Tag names differ
    between TallyPrime releases, so they are found by meaning (path / tag patterns), never by a fixed list. Only rows Tally
    actually holds are written; anything absent stays absent and the use case falls back to the owner's documents."""
    bom, reorder, vendors, budgets, budget_month = [], [], [], [], []
    for si in M.get("STOCKITEM", []):
        fg = _s(si.get("@NAME") or si.get("NAME"))
        for p, d, parents in _walk(si):
            if "COMPONENT" in p.upper() and d.get("STOCKITEMNAME") and _s(d.get("STOCKITEMNAME")) != fg:
                q = _qty(d.get("ACTUALQTY") or d.get("BILLEDQTY") or d.get("QUANTITY"))
                head = next((x for x in reversed(parents) if any("BASICQTY" in k or "COMPONENTLISTNAME" in k for k in x)), {})
                basic = next((_qty(v) for k, v in head.items() if "BASICQTY" in k), 0.0) or 1.0
                if q:
                    bom.append({"finished_good": fg, "bom_name": _s(head.get("COMPONENTLISTNAME") or head.get("NAME")),
                                "component": _s(d.get("STOCKITEMNAME")), "qty_per_unit": round(q / basic, 6),
                                "nature": _s(d.get("NATUREOFITEM")), "godown": _s(d.get("GODOWNNAME")), "source": "Tally"})
        lvl = next((_qty(v) for k, v in si.items() if "REORDER" in k.upper() and _qty(v)), 0.0)
        moq = next((_qty(v) for k, v in si.items() if "MINIMUMORDER" in k.upper() and _qty(v)), 0.0)
        if lvl or moq:
            reorder.append({"item": fg, "reorder_level": lvl, "minimum_order": moq, "source": "Tally"})
    for led in M.get("LEDGER", []):
        name = _s(led.get("@NAME") or led.get("NAME"))
        found = [(p, d) for p, d, _ in _walk(led) if any(("MSME" in k or "ENTERPRISE" in k) for k in d)]
        cat = udyam = eff = ueff = ""
        for p, d in found:                                    # registration history: the latest effective entry wins
            e_ = next((_d(v) for k, v in d.items() if any(t in k for t in ("DATE", "FROM", "EFFECTIVE")) and _d(v)), "")
            c_ = next((_s(v) for k, v in d.items() if ("ENTERPRISE" in k or "MSMECATEGORY" in k or "TYPEOF" in k) and _s(v)), "")
            u_ = next((_s(v) for k, v in d.items() if "UDYAM" in k and _s(v)), "")
            if c_ and e_ >= eff:
                cat, eff = c_, e_
            if u_ and (e_ >= ueff or not udyam):            # the Udyam number need not be repeated on every entry
                udyam, ueff = u_, e_
        if cat:
            vendors.append({"vendor": name, "msme_category": cat, "udyam": udyam, "effective_from": eff,
                            "credit_days": _days(led.get("BILLCREDITPERIOD")), "written_agreement": "", "source": "Tally"})
    for b in M.get("BUDGET", []):
        bname = _s(b.get("@NAME") or b.get("NAME"))
        frm = next((_d(v) for k, v in b.items() if "FROM" in k or "START" in k), "")
        to = next((_d(v) for k, v in b.items() if k.endswith(("TO", "TODATE")) or "ENDING" in k), "")
        for p, d, _ in _walk(b):
            acc = _s(d.get("LEDGERNAME") or d.get("GROUPNAME") or (d.get("NAME") if p else ""))
            if p and acc and d.get("AMOUNT") not in (None, ""):
                r = {"budget": bname, "from": frm, "to": to, "account": acc, "amount": abs(_num(d.get("AMOUNT"))),
                     "budget_type": _s(d.get("BUDGETTYPE") or d.get("TYPEOFBUDGET")), "source": "Tally"}
                budgets.append(r)
                if frm and to and frm[:7] == to[:7]:      # monthly use cases get only budgets Tally holds month by month
                    budget_month.append({"month": frm[:7], "ledger": acc, "budget": r["amount"], "source": "Tally"})
    return {"register_bom": bom, "register_reorder_levels": reorder, "register_vendor_master": vendors,
            "register_budget": budget_month, "budgets_tally": budgets}


def stage(company, kind="incremental", mirror_log=None):
    """Write a classic-format staging snapshot from the mirror. Returns a manifest dict like tally_connector.fetch()."""
    mdir = os.path.join(tc.company_dir(company), "mirror")
    req = tc.load_yaml(os.path.join(tc.CFG, "data_requirements.yaml"))["datasets"]
    run_id = dt.datetime.now().strftime("%Y%m%dT%H%M%S") + "_mirror"
    st = os.path.join(tc.company_dir(company), "staging", run_id)
    extra = {"company_id": tc.safe_name(company), "sync_run_id": run_id,
             "extracted_at": dt.datetime.now().isoformat(timespec="seconds"), "source": "TALLY_MIRROR"}
    counts = {}
    M = {}
    for p in glob.glob(os.path.join(mdir, "objects", "masters", "*.jsonl.gz")):
        M[os.path.basename(p).split(".")[0]] = list(read_jsonl(p))
    for ds, typ in (("groups", "GROUP"), ("ledgers", "LEDGER"), ("stock_items", "STOCKITEM"), ("voucher_types", "VOUCHERTYPE"), ("company", "COMPANY")):
        rows = [master_row(o, req[ds]["fields"]) for o in M.get(typ, [])]
        counts[ds] = write(os.path.join(st, f"{ds}.csv"), rows, extra)
    for ds, sp in req.items():                                   # optional masters (cost centres, godowns, units ...)
        if sp.get("optional") and sp.get("kind") == "collection":
            typ = sp["tally_type"].upper()
            if M.get(typ): counts[ds] = write(os.path.join(st, f"{ds}.csv"), [master_row(o, sp["fields"]) for o in M[typ]], extra)
    parent = {(o.get("@NAME") or o.get("NAME")): (o.get("PARENT") or "") for o in M.get("VOUCHERTYPE", [])}
    V, L, B, I, K, C, X = [], [], [], [], [], [], []
    cmp = {"GSTREGISTRATIONNUMBER": {}, "STATENAME": {}, "GSTREGISTRATIONTYPE": {}}     # company GST details as Tally prints them on vouchers
    for p in sorted(glob.glob(os.path.join(mdir, "objects", "vouchers", "*.jsonl.gz"))):
        for o in read_jsonl(p):
            key = o.get("_key") or o.get("GUID")
            for f, t in (("GSTREGISTRATIONNUMBER", "CMPGSTIN"), ("STATENAME", "CMPGSTSTATE"), ("GSTREGISTRATIONTYPE", "CMPGSTREGISTRATIONTYPE")):
                x = _s(o.get(t))
                if x: cmp[f][x] = cmp[f].get(x, 0) + 1
            vt = o.get("VOUCHERTYPENAME") or o.get("@VCHTYPE") or ""
            base = parent.get(vt) or vt
            led = list(o.get("ALLLEDGERENTRIES") or o.get("LEDGERENTRIES") or [])
            invs = o.get("ALLINVENTORYENTRIES") or o.get("INVENTORYENTRIES") or []
            if base in NON_POSTING:                        # orders, delivery / receipt notes, stock journals: no ledger effect in Tally
                led = []
            elif not o.get("ALLLEDGERENTRIES"):            # invoice mode: sales / purchase ledger amounts sit inside each item line
                led += [a for e in invs for a in (e.get("ACCOUNTINGALLOCATIONS") or []) if a.get("LEDGERNAME")]
            dr = cr = 0.0
            party_line = ""
            for i, e in enumerate(led, 1):
                C.extend(_cost_centres(key, i, e))
                a = _num(e.get("AMOUNT"))
                if a < 0: dr += -a
                else: cr += a
                isp = e.get("ISPARTYLEDGER", "")
                if isp == "Yes" and not party_line: party_line = e.get("LEDGERNAME", "")
                L.append({"voucher_key": key, "line_seq": i, "ledger": e.get("LEDGERNAME", ""), "amount": a, "dr_cr": "Dr" if a < 0 else "Cr",
                          "is_party": isp, "gst_rate": _s(e.get("RATEOFINVOICETAX") or e.get("GSTRATE") or "")})
                for j, b in enumerate(e.get("BILLALLOCATIONS") or [], 1):
                    if not (b.get("NAME") or b.get("AMOUNT")): continue
                    cp = b.get("BILLCREDITPERIOD"); cp = _find(cp, "BILLCREDITPERIOD") if isinstance(cp, (dict, list)) else _s(cp)
                    B.append({"voucher_key": key, "line_seq": i, "bill_seq": j, "ledger": e.get("LEDGERNAME", ""), "bill_name": _s(b.get("NAME")),
                              "bill_type": _s(b.get("BILLTYPE")), "amount": _num(b.get("AMOUNT")), "credit_period": cp})
                for b in e.get("BANKALLOCATIONS") or []:
                    if not (b.get("INSTRUMENTNUMBER") or b.get("TRANSACTIONTYPE")): continue
                    K.append({"voucher_key": key, "line_seq": i, "ledger": e.get("LEDGERNAME", ""), "instrument_no": _s(b.get("INSTRUMENTNUMBER")),
                              "instrument_date": _d(b.get("INSTRUMENTDATE")), "bank": _s(b.get("BANKNAME")), "mode": _s(b.get("TRANSACTIONTYPE")),
                              "payee_ifsc": _s(b.get("IFSCODE")), "payee_account": _s(b.get("ACCOUNTNUMBER")), "amount": _num(b.get("AMOUNT")),
                              "bankers_date": _d(b.get("BANKERSDATE"))})
            sj = [(e, "in") for e in o.get("INVENTORYENTRIESIN") or []] + [(e, "out") for e in o.get("INVENTORYENTRIESOUT") or []]
            for n, (e, side) in enumerate([(e, "") for e in invs] + sj, 1):
                aq, au = tc.qty_unit(_s(e.get("ACTUALQTY"))); bq, bu = tc.qty_unit(_s(e.get("BILLEDQTY")))
                rate, _ = tc.qty_unit(_s(e.get("RATE")).split("/")[0])
                ba = (e.get("BATCHALLOCATIONS") or [{}])[0]; acc = (e.get("ACCOUNTINGALLOCATIONS") or [{}])[0]
                I.append({"voucher_key": key, "inv_seq": n, "item": _s(e.get("STOCKITEMNAME")), "ledger": _s(acc.get("LEDGERNAME")),
                          "actual_qty": aq, "billed_qty": bq or aq, "unit": au or bu, "rate": rate, "discount_pct": _num(e.get("DISCOUNT")),
                          "amount": _num(e.get("AMOUNT")), "is_inward": _s(e.get("ISDEEMEDPOSITIVE")) or {"in": "Yes", "out": "No"}.get(side, ""),
                          "sj_side": side, "hsn": _s(e.get("GSTHSNNAME") or e.get("HSNCODE")),
                          "godown": _s(ba.get("GODOWNNAME")), "batch": _s(ba.get("BATCHNAME")), "order_no": _s(ba.get("ORDERNO")),
                          "tracking_no": _s(ba.get("TRACKINGNUMBER")), "order_due": _d(ba.get("ORDERDUEDATE"))})
            for kind, lst in (("order", o.get("INVOICEORDERLIST")), ("delivery_note", o.get("INVOICEDELNOTES"))):
                for x in lst or []:
                    no = next((_s(v) for k, v in x.items() if ("NO" in k or "NOTE" in k) and _s(v)), "")
                    if no: X.append({"voucher_key": key, "link": kind, "number": no, "date": next((_d(v) for k, v in x.items() if "DATE" in k), "")})
            V.append({"GUID": o.get("GUID") or key, "MASTERID": _s(o.get("MASTERID")), "ALTERID": _s(o.get("ALTERID")), "DATE": _d(o.get("DATE")),
                      "VOUCHERTYPENAME": vt, "VOUCHERNUMBER": _s(o.get("VOUCHERNUMBER")), "REFERENCE": _s(o.get("REFERENCE")),
                      "REFERENCEDATE": _d(o.get("REFERENCEDATE")), "PARTYLEDGERNAME": _s(o.get("PARTYLEDGERNAME")) or party_line,
                      "NARRATION": _s(o.get("NARRATION")), "ISCANCELLED": _s(o.get("ISCANCELLED")) or "No", "ISOPTIONAL": _s(o.get("ISOPTIONAL")) or "No",
                      "ISINVOICE": _s(o.get("ISINVOICE")), "PARTYGSTIN": _s(o.get("PARTYGSTIN")), "PLACEOFSUPPLY": _s(o.get("PLACEOFSUPPLY")),
                      "ENTEREDBY": _s(o.get("ENTEREDBY")), "ALTEREDBY": _s(o.get("ALTEREDBY")), "voucher_key": key, "ACTION": "",
                      "total_debit": round(dr, 2), "total_credit": round(cr, 2), "dataset": "orders" if base in ORDER_BASES else "vouchers",
                      "BASETYPE": base})
    # The company master in 'All Masters' carries no GST details; Tally prints them on every voucher (CMPGSTIN / CMPGSTSTATE).
    cpath = os.path.join(st, "company.csv")
    with open(cpath, encoding="utf-8", newline="") as f: crow = list(csv.DictReader(f))
    if not crow: crow = [{"NAME": company}]
    for f_, seen in cmp.items():
        if seen and not crow[0].get(f_): crow[0][f_] = max(seen, key=seen.get)
    if not crow[0].get("NAME"): crow[0]["NAME"] = company
    if len(cmp["GSTREGISTRATIONNUMBER"]) > 1: crow[0]["OTHER_GSTINS"] = ";".join(k for k in cmp["GSTREGISTRATIONNUMBER"] if k != crow[0]["GSTREGISTRATIONNUMBER"])
    write(cpath, crow, {})
    # Bill-wise outstanding = opening bills on the party ledgers (Tally keeps them on the ledger master) + every live
    # voucher's bill allocations - the same figures Tally's Bill collection gives (the classic connector's 'bills').
    live = {v["voucher_key"] for v in V if v["ISCANCELLED"] != "Yes" and v["ISOPTIONAL"] != "Yes" and v["dataset"] == "vouchers"}
    vdate = {v["voucher_key"]: v["DATE"].replace("-", "") for v in V}
    bills = {}
    for o in M.get("LEDGER", []):
        for b in o.get("BILLALLOCATIONS") or []:
            k = (o.get("@NAME") or o.get("NAME") or "", _s(b.get("NAME")))
            bills[k] = {"NAME": k[1], "PARENT": k[0], "BILLDATE": _s(b.get("BILLDATE")), "OPENINGBALANCE": _num(b.get("OPENINGBALANCE")),
                        "CLOSINGBALANCE": _num(b.get("OPENINGBALANCE")), "BILLCREDITPERIOD": _s(b.get("BILLCREDITPERIOD")), "BILLDUEDATE": ""}
    for b in B:
        if b["voucher_key"] not in live: continue
        k = (b["ledger"], b["bill_name"] or "On Account")          # blank reference = On Account, as Tally shows it
        r = bills.setdefault(k, {"NAME": k[1], "PARENT": k[0], "BILLDATE": vdate.get(b["voucher_key"], ""), "OPENINGBALANCE": 0.0,
                                 "CLOSINGBALANCE": 0.0, "BILLCREDITPERIOD": b["credit_period"], "BILLDUEDATE": ""})
        r["CLOSINGBALANCE"] += b["amount"]
        if not r["BILLCREDITPERIOD"] and b["credit_period"]: r["BILLCREDITPERIOD"] = b["credit_period"]
        d = vdate.get(b["voucher_key"], "")
        if d and (not r["BILLDATE"] or (b["bill_type"] == "New Ref" and r["OPENINGBALANCE"] == 0 and d < r["BILLDATE"])): r["BILLDATE"] = d
    for r in bills.values(): r["CLOSINGBALANCE"] = round(r["CLOSINGBALANCE"], 2)
    # Tally's Bill collection (kept in mirror/objects/masters/BILL) ties out to the trial balance for fewer party ledgers than
    # this rebuild, so the rebuild is used; set FLOWIQ_USE_TALLY_BILLS=1 to use Tally's Bill collection instead.
    if os.environ.get("FLOWIQ_USE_TALLY_BILLS") and M.get("BILL"):
        bills = {k: {"NAME": _s(o.get("@NAME") or o.get("NAME")), "PARENT": _s(o.get("PARENT")), "BILLDATE": _s(o.get("BILLDATE")),
                     "OPENINGBALANCE": _num(o.get("OPENINGBALANCE")), "CLOSINGBALANCE": _num(o.get("CLOSINGBALANCE")),
                     "BILLCREDITPERIOD": _s(o.get("BILLCREDITPERIOD")), "BILLDUEDATE": _s(o.get("BILLDUEDATE"))} for k, o in
                 ((i, o) for i, o in enumerate(M["BILL"]))}
    counts["bills"] = write(os.path.join(st, "bills.csv"), list(bills.values()), extra)
    # Ledger opening balance: the master export gives the opening at the start of the books; Tally's Ledger collection
    # (what the classic connector and detect_changes expect) gives the opening of the CURRENT financial year. Same figure
    # is rebuilt here: books opening + every live voucher line dated before the current FY start.
    today = dt.date.today(); fy0 = (today.year if today.month >= 4 else today.year - 1)
    cps = f"{fy0}-04-01"
    before = {}
    lk = {v["voucher_key"]: v["DATE"] for v in V if v["voucher_key"] in live}
    for l in L:
        d = lk.get(l["voucher_key"])
        if d and d < cps: before[l["ledger"]] = before.get(l["ledger"], 0.0) + l["amount"]
    lp = os.path.join(st, "ledgers.csv")
    with open(lp, encoding="utf-8", newline="") as f: rows = list(csv.DictReader(f))
    for r in rows:
        r["BOOKS_OPENINGBALANCE"] = r.get("OPENINGBALANCE", "")
        r["OPENINGBALANCE"] = f"{_num(r.get('OPENINGBALANCE')) + before.get(r['NAME'], 0.0):.2f}"
    write(lp, rows, {})
    for n, rows in registers(M).items():
        counts[n] = write(os.path.join(st, f"{n}.csv"), rows, {})
    for n, rows in (("vouchers", V), ("voucher_lines", L), ("bill_allocations", B), ("inventory_lines", I), ("bank_allocations", K),
                    ("cost_centre_lines", C), ("voucher_links", X)):
        counts["rows_" + n if n != "vouchers" else "vouchers"] = write(os.path.join(st, f"{n}.csv"), rows, extra)
    ms = json.load(open(os.path.join(mdir, "state.json"), encoding="utf-8")) if os.path.exists(os.path.join(mdir, "state.json")) else {}
    ok = (mirror_log or {}).get("status") in (None, "OK") and len(V) == ms.get("vouchers_in_tally", len(V))
    man = {"run_id": run_id, "run_type": "full" if kind == "full" else "incremental", "company": company, "source": "TALLY_MIRROR",
           "from": ms.get("books_from", ""), "to": dt.date.today().strftime("%Y%m%d"), "counts": counts, "errors": [],
           "status": "SUCCESS" if ok else "PARTIAL", "vouchers_complete": bool(ok), "staging": os.path.relpath(st, tc.ROOT),
           "mirror": {k: (mirror_log or {}).get(k) for k in ("run_id", "kind", "vouchers_fetched", "vouchers_stored", "vouchers_in_tally", "storage_mb")},
           "started_at": extra["extracted_at"], "finished_at": dt.datetime.now().isoformat(timespec="seconds")}
    if not ok: man["notes"] = ["the mirror is not complete yet (it resumes next run): deletions are not applied from this snapshot"]
    json.dump(man, open(os.path.join(st, "manifest.json"), "w", encoding="utf-8"), indent=2)
    return man


def fetch_all(run_type="incremental"):
    """Drop-in for tally_connector.cmd_fetch_all(): mirror + stage every enabled company in config/companies.yaml."""
    cfg = tc.settings()
    cy = tc.load_yaml(os.path.join(tc.CFG, "companies.yaml")) or {}
    wanted = [c["tally_name"] for c in (cy.get("companies") or []) if isinstance(c, dict) and c.get("enabled", True) is not False]
    if not wanted: return []
    open_cos = {c["NAME"] for c in tc.cmd_companies(cfg, quiet=True)}
    out = []
    for co in wanted:
        if co not in open_cos:
            out.append({"company": co, "status": "FAILED", "counts": {}, "errors": [{"error": f"'{co}' is not open in Tally"}]}); continue
        try:
            log = tm.run(co, "full" if run_type in ("full", "month_end") else "auto")
            if log.get("status") == "STOPPED":
                out.append({"company": co, "status": "INCOMPLETE", "counts": {"vouchers": log.get("vouchers_stored", 0)},
                            "errors": [{"error": log.get("stopped") or "mirror stopped"}]}); continue
            out.append(stage(co, "full" if run_type in ("full", "month_end") else "incremental", log))
        except Exception as e:
            out.append({"company": co, "status": "FAILED", "counts": {}, "errors": [{"error": str(e)[:300]}]})
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--company", required=True); ap.add_argument("--mode", default="auto")
    ap.add_argument("--stage-only", action="store_true"); a = ap.parse_args()
    log = None if a.stage_only else tm.run(a.company, a.mode)
    print(json.dumps(stage(a.company, "full" if a.mode == "full" else "incremental", log), indent=1)[:2000])
