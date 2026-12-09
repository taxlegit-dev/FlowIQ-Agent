"""society_fixture.py - builds a FlowIQ company folder from a housing-society golden dataset (Tally import XML + exports),
in the same layout the agent stores after a Tally sync and an evidence intake. Used only to test UC55-UC65.

    python tests/society_fixture.py <dataset_dir> <legacy_root> <company_id>

Tally XML -> data/masters (ledgers, groups), data/transactions (vouchers, voucher_lines, bill_allocations), data/balances
(trial balance), masters/bills_raw_latest.csv (opening bills). Each source file -> evidence/files/<type>/ (Excel registers
read from their heading row, sheets stacked) + evidence/evidence_index.csv. The answer key is never copied.
"""
import csv, json, os, re, shutil, sys, collections, datetime as dt
from lxml import etree
import openpyxl

# file-name pattern -> evidence type (the agent's intake classifies by keywords / folder; here the mapping is explicit)
TYPES = [
    (r"MyGate_Payments", "society_payments"), (r"PG_Settlement", "gateway_settlement"), (r"Flats_and_Residents", "residents_register"),
    (r"Flat_Register", "flat_register"), (r"Maintenance_Bills", "society_bills"), (r"Move_In_Move_Out", "move_register"),
    (r"Amenity_Bookings", "amenity_bookings"), (r"NOC_Requests", "noc_register"), (r"Work_Permits", "work_permits"),
    (r"Staff_Attendance", "staff_attendance"), (r"Staff_Master", "staff_master"), (r"Vendor_Visits", "gate_register"),
    (r"Vehicle_Entries", "gate_register"), (r"Helpdesk", "helpdesk_tickets"), (r"Flat_Activity", "flat_activity"),
    (r"Patrol_Summary", "patrol_summary"), (r"Dues_Report", "member_dues_register"),
    (r"Monthly_Consumption", "meter_consumption"), (r"Common_Area_Meters", "common_meters"), (r"Main_Incomer", "meter_incomer"),
    (r"Tamper", "meter_events"), (r"Tariff", "meter_tariff"), (r"DISCOM_Bills_Summary", "discom_bills"),
    (r"DG_Logbook", "dg_logbook"), (r"Contracts_Register", "contracts_register"), (r"Tanker_Slips", "tanker_slips"),
    (r"FD_Register", "fd_register"), (r"Certificates_Register", "certificates_register"), (r"MC_Minutes", "mc_minutes"),
    (r"MC_Members", "committee_members"), (r"Form_26AS_Part_I", "form26as"), (r"GSTR3B_Summary", "gstr3b_summary"),
    (r"Callback", "vendor_change_log"), (r"Rakshak_ECR_Sep-2026\.txt", "pf_ecr"), (r"Bank_Statement", "bank_records"),
    (r"Budget_FY", "society_budget"), (r"Insurance_Register", "insurance_register"),
]


def num(x):
    try: return float(str(x).replace(",", "")) if str(x).strip() else 0.0
    except ValueError: return 0.0


def wcsv(path, rows, cols):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore"); w.writeheader(); w.writerows(rows)


def tally(ds, out, cid):
    m = etree.parse(os.path.join(ds, "01_Tally", "01_Masters.xml")); v = etree.parse(os.path.join(ds, "01_Tally", "02_Vouchers.xml"))
    groups = [dict(NAME=g.get("NAME"), PARENT=g.findtext("PARENT") or "", is_active="True") for g in m.iter("GROUP")]
    base = {vt.get("NAME"): vt.findtext("PARENT") for vt in m.iter("VOUCHERTYPE")}
    led, braw, opening = [], [], {}
    for l in m.iter("LEDGER"):
        pd_ = l.find("PAYMENTDETAILS.LIST"); ob = num(l.findtext("OPENINGBALANCE")); opening[l.get("NAME")] = ob
        led.append(dict(NAME=l.get("NAME"), PARENT=l.findtext("PARENT"), OPENINGBALANCE=ob, PARTYGSTIN=l.findtext("PARTYGSTIN") or "",
                        INCOMETAXNUMBER=l.findtext("INCOMETAXNUMBER") or "", LEDGERMOBILE=l.findtext("LEDGERMOBILE") or "", EMAIL=l.findtext("EMAIL") or "",
                        NARRATION=l.findtext("NARRATION") or "", ALTEREDON=l.findtext("ALTEREDON") or "", ALTEREDBY=l.findtext("ALTEREDBY") or "",
                        BANKNAME=pd_.findtext("BANKNAME") if pd_ is not None else "", IFSCODE=pd_.findtext("IFSCODE") if pd_ is not None else "",
                        ACCOUNTNUMBER=pd_.findtext("ACCOUNTNUMBER") if pd_ is not None else "",
                        ISBILLWISEON="Yes" if l.findall("BILLALLOCATIONS.LIST") or (l.findtext("PARENT") or "").startswith(("Members", "Builder")) else "",
                        is_active="True"))
        for b in l.findall("BILLALLOCATIONS.LIST"):
            braw.append(dict(NAME=b.findtext("NAME"), PARENT=l.get("NAME"), BILLDATE=b.findtext("BILLDATE"), OPENINGBALANCE=num(b.findtext("OPENINGBALANCE")),
                             BILLCREDITPERIOD=b.findtext("BILLCREDITPERIOD") or ""))
    V, L, B = [], [], []
    bal = collections.defaultdict(float); dr = collections.defaultdict(float); cr = collections.defaultdict(float)
    for i, x in enumerate(v.iter("VOUCHER")):
        k = x.findtext("GUID") or f"{cid}-{i}"; d = dt.datetime.strptime(x.findtext("DATE"), "%Y%m%d").date().isoformat()
        vt = x.findtext("VOUCHERTYPENAME"); bt = base.get(vt, vt)
        ents = x.findall("ALLLEDGERENTRIES.LIST"); tot = sum(-num(e.findtext("AMOUNT")) for e in ents if num(e.findtext("AMOUNT")) < 0)
        hd = dict(voucher_key=k, txn_date=d, VOUCHERTYPENAME=vt, BASETYPE=bt, PARTYLEDGERNAME=x.findtext("PARTYLEDGERNAME") or "", is_active="True")
        V.append(dict(hd, GUID=k, DATE=d, VOUCHERNUMBER=x.findtext("VOUCHERNUMBER") or "", REFERENCE=x.findtext("REFERENCE") or "",
                      NARRATION=x.findtext("NARRATION") or "", ISCANCELLED="No", ISOPTIONAL="No", total_debit=round(tot, 2), total_credit=round(tot, 2)))
        for j, e in enumerate(ents, 1):
            a = num(e.findtext("AMOUNT")); ln = e.findtext("LEDGERNAME")
            L.append(dict(hd, line_key=f"{k}|{j}|{ln}", line_seq=j, ledger=ln, amount=a, dr_cr="Dr" if a < 0 else "Cr",
                          is_party="Yes" if e.findtext("ISPARTYLEDGER") == "Yes" else ""))
            bal[ln] += a; (dr if a < 0 else cr)[ln] += abs(a)
            for s, b in enumerate(e.findall("BILLALLOCATIONS.LIST"), 1):
                B.append(dict(hd, bill_key=f"{k}|{j}|{s}", line_seq=j, bill_seq=s, ledger=ln, bill_name=b.findtext("NAME"), bill_type=b.findtext("BILLTYPE"),
                              amount=num(b.findtext("AMOUNT")), credit_period=b.findtext("BILLCREDITPERIOD") or ""))
    last = max(r["txn_date"] for r in V)
    gp = {g["NAME"]: g["PARENT"] for g in groups}
    def prim(g):
        for _ in range(10):
            if gp.get(g): g = gp[g]
            else: return g
        return g
    TB = [dict(ledger=l["NAME"], PARENT=l["PARENT"], primary_group=prim(l["PARENT"]), opening=-l["OPENINGBALANCE"], dr=dr[l["NAME"]], cr=cr[l["NAME"]],
               closing=round(-l["OPENINGBALANCE"] + bal[l["NAME"]], 2), period_from="2026-04-01", as_on=last) for l in led]
    D = os.path.join(out, "companies", cid, "data")
    wcsv(os.path.join(D, "masters", "groups.csv"), groups, list(groups[0]))
    wcsv(os.path.join(D, "masters", "ledgers.csv"), led, list(led[0]))
    wcsv(os.path.join(D, "masters", "bills_raw_latest.csv"), braw, ["NAME", "PARENT", "BILLDATE", "OPENINGBALANCE", "BILLCREDITPERIOD"])
    wcsv(os.path.join(D, "masters", "stock_items.csv"), [], ["NAME"])
    T = os.path.join(D, "transactions", "FY2026-27", "all")
    wcsv(os.path.join(T, "vouchers.csv"), V, list(V[0])); wcsv(os.path.join(T, "voucher_lines.csv"), L, list(L[0])); wcsv(os.path.join(T, "bill_allocations.csv"), B, list(B[0]))
    for n in ("inventory_lines", "gst_lines"): wcsv(os.path.join(T, f"{n}.csv"), [], ["voucher_key", "is_active"])
    S = os.path.join(D, "balances", last)
    wcsv(os.path.join(S, "trial_balance.csv"), TB, list(TB[0]))
    for n in ("bills_receivable", "bills_payable"):          # the agent builds these from Tally's bill-wise reports; empty here
        wcsv(os.path.join(S, f"{n}.csv"), [], ["party", "bill_ref", "bill_date", "due_date", "due_basis", "overdue_days", "outstanding", "source", "as_on"])
    wcsv(os.path.join(S, "stock_summary.csv"), [], ["item", "closing_qty", "closing_value"])
    # previous sync of the vendor bank details (the connector's own snapshot)
    snap = os.path.join(ds, "01_Tally", "connector_snapshots")
    if os.path.isdir(snap):
        for f in os.listdir(snap): shutil.copy(os.path.join(snap, f), os.path.join(D, "masters", "prev_" + f))
    return len(V), last


def header_rows(rows):
    h = next(i for i, r in enumerate(rows) if r and sum(c is not None and str(c).strip() != "" for c in r) >= 3)
    cols = [str(c) if c is not None else f"col{j}" for j, c in enumerate(rows[h])]
    return cols, [r for r in rows[h + 1:] if any(c is not None and str(c).strip() for c in r)]


def evidence(ds, out, cid):
    rows = []; E = os.path.join(out, "companies", cid, "evidence")
    for a, _, fs in os.walk(ds):
        if "99_Answer_Key" in a or "_tools" in a or "12_FlowIQ_Output" in a or "01_Tally" in a: continue
        for f in sorted(fs):
            t = next((t for p, t in TYPES if re.search(p, f)), None)
            if not t: continue
            src = os.path.join(a, f); dst_dir = os.path.join(E, "files", t); os.makedirs(dst_dir, exist_ok=True)
            if f.lower().endswith(".xlsx"):
                wb = openpyxl.load_workbook(src, data_only=True); allr, cols = [], None
                for ws in wb.worksheets:
                    c, body = header_rows(list(ws.iter_rows(values_only=True)))
                    cols = cols or c; allr += [dict(zip(c, ["" if x is None else (x.isoformat()[:10] if hasattr(x, "isoformat") else x) for x in r])) for r in body]
                dst = os.path.join(dst_dir, os.path.splitext(f)[0] + ".csv"); wcsv(dst, allr, cols)
            elif f.lower().endswith(".txt") and t == "pf_ecr":
                dst = os.path.join(dst_dir, os.path.splitext(f)[0] + ".csv")
                wcsv(dst, [dict(uan=l.split("#~#")[0], name=l.split("#~#")[1]) for l in open(src, encoding="utf-8") if "#~#" in l], ["uan", "name"])
            else:
                dst = os.path.join(dst_dir, f); shutil.copy(src, dst)
            rows.append(dict(source="dataset", kind="folder", label="Real", type=t, file=os.path.relpath(dst, out).replace("\\", "/"), party="", refs="", status="ok"))
    wcsv(os.path.join(E, "evidence_index.csv"), rows, ["source", "kind", "label", "type", "file", "party", "refs", "status"])
    return len(rows)


if __name__ == "__main__":
    ds, out, cid = sys.argv[1:4]
    shutil.rmtree(os.path.join(out, "companies", cid), ignore_errors=True)
    n, last = tally(ds, out, cid); e = evidence(ds, out, cid)
    st = os.path.join(out, "companies", cid, "state"); os.makedirs(st, exist_ok=True)      # books read on the dataset's closing date
    json.dump({"last_good_sync": last, "latest_voucher_date": last}, open(os.path.join(st, "sync_state.json"), "w"))
    print(f"{cid}: {n} vouchers to {last}; {e} evidence files")
