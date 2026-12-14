"""Third-party connectors on the engine side: suggestions from a company's own Tally data (config/connectors.yaml), connector
files arriving typed through the evidence intake, the Flipkart reconciliation (UC66), and the run summary keeping counts only."""
import csv
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from flowiq_engine.settings import LEGACY

sys.path.insert(0, str(LEGACY / "scripts"))
CID = "_pytest_connectors"
CO = LEGACY / "companies" / CID


def _w(p: Path, rows: list[dict]):
    p.parent.mkdir(parents=True, exist_ok=True)
    cols = list(rows[0]) if rows else ["x"]
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols); w.writeheader(); w.writerows(rows)


@pytest.fixture()
def company():
    """A trader selling on Flipkart (sales, receipts, credit notes) with input GST and no GSTR-2B; nothing about Amazon."""
    shutil.rmtree(CO, ignore_errors=True)
    d = CO / "data"
    _w(d / "masters" / "groups.csv", [{"NAME": "Sundry Debtors", "PARENT": ""}, {"NAME": "Duties & Taxes", "PARENT": ""}, {"NAME": "Sales Accounts", "PARENT": ""},
                                      {"NAME": "Bank Accounts", "PARENT": ""}, {"NAME": "Sundry Creditors", "PARENT": ""}])
    _w(d / "masters" / "ledgers.csv", [{"NAME": n, "PARENT": p, "OPENINGBALANCE": "0"} for n, p in
                                       (("Flipkart Internet Pvt Ltd", "Sundry Debtors"), ("Sales", "Sales Accounts"), ("Input CGST", "Duties & Taxes"),
                                        ("HDFC Bank", "Bank Accounts"), ("Supplier A", "Sundry Creditors"))])
    V, L = [], []
    def v(k, date, base, party, ref, narr, lines):
        V.append({"voucher_key": k, "VOUCHERNUMBER": k, "VOUCHERTYPENAME": base, "BASETYPE": base, "PARTYLEDGERNAME": party, "REFERENCE": ref,
                  "NARRATION": narr, "txn_date": date, "ISCANCELLED": "No", "ISOPTIONAL": "No", "total_debit": str(sum(-a for _, a in lines if a < 0)), "is_active": "True"})
        for i, (led, a) in enumerate(lines, 1):
            L.append({"voucher_key": k, "line_seq": i, "ledger": led, "amount": a, "txn_date": date, "BASETYPE": base, "VOUCHERTYPENAME": base, "PARTYLEDGERNAME": party, "is_active": "True"})
    for m in range(4, 11):
        v(f"S{m}", f"2026-{m:02d}-10", "Sales", "Flipkart Internet Pvt Ltd", "", "Flipkart sales", [("Flipkart Internet Pvt Ltd", -100000), ("Sales", 100000)])
        v(f"R{m}", f"2026-{m:02d}-20", "Receipt", "Flipkart Internet Pvt Ltd", f"UTR{m}", "Flipkart payout", [("HDFC Bank", -95000), ("Flipkart Internet Pvt Ltd", 95000)])
        for j in range(5):
            v(f"P{m}{j}", f"2026-{m:02d}-{j + 3:02d}", "Purchase", "Supplier A", f"INV{m}{j}", "", [("Input CGST", -900), ("Supplier A", 900)])
    v("C9", "2026-09-25", "Credit Note", "Flipkart Internet Pvt Ltd", "", "Flipkart return", [("Sales", -2000), ("Flipkart Internet Pvt Ltd", 2000)])
    t = d / "transactions" / "FY" / "all"
    _w(t / "vouchers.csv", V); _w(t / "voucher_lines.csv", L)
    for n in ("bill_allocations", "inventory_lines", "gst_lines"): _w(t / f"{n}.csv", [])
    b = d / "balances" / "2026-10-31"
    _w(b / "trial_balance.csv", [{"ledger": "Sales", "PARENT": "Sales Accounts", "primary_group": "Sales Accounts", "opening": 0, "dr": 0, "cr": 0, "closing": 0}])
    for n in ("bills_receivable", "bills_payable"):
        _w(b / f"{n}.csv", [{"party": "", "bill_ref": "", "bill_date": "", "due_date": "", "due_basis": "", "overdue_days": "", "outstanding": "", "source": "", "as_on": ""}][:0] or [])
        (b / f"{n}.csv").write_text("party,bill_ref,bill_date,due_date,due_basis,overdue_days,outstanding,source,as_on\n")
    (b / "stock_summary.csv").write_text("item,closing_qty,closing_value\n")
    (d / "masters" / "stock_items.csv").write_text("NAME\n"); (d / "masters" / "bills_raw_latest.csv").write_text("NAME,PARENT,BILLDATE,OPENINGBALANCE,BILLCREDITPERIOD\n")
    (CO / "state").mkdir(parents=True, exist_ok=True)
    (CO / "state" / "sync_state.json").write_text(json.dumps({"last_good_sync": "2026-10-31"}))
    import common; common._RULES.clear()
    yield CO
    shutil.rmtree(CO, ignore_errors=True)
    shutil.rmtree(LEGACY / "config" / "companies" / CID, ignore_errors=True)


def test_catalogue_is_consistent():
    C = yaml.safe_load((LEGACY / "config" / "connectors.yaml").read_text(encoding="utf-8"))["connectors"]
    E = yaml.safe_load((LEGACY / "config" / "evidence_types.yaml").read_text(encoding="utf-8"))
    R = yaml.safe_load((LEGACY / "config" / "rules.yaml").read_text(encoding="utf-8"))
    assert set(C) == {"amazon", "flipkart", "gst_portal", "zoho_crm"}
    for k, c in C.items():
        assert all(t in E["types"] for t in c["produces"]), k
        assert all(u in R["use_cases"] for u in c["use_cases"]), k
        assert c["benefit"] and c["manual"] and c["signals"]["min_vouchers"] > 0


def test_suggestions_follow_the_books(company):
    import connector_suggest as cs
    res = cs.run(CID)
    by = {s["connector"]: s for s in res["suggestions"]}
    assert set(by) == {"flipkart", "gst_portal"}                         # nothing in the books says Amazon
    assert by["flipkart"]["strength"] == "recommended" and by["flipkart"]["signals"]["vouchers"] == 15
    assert by["flipkart"]["use_cases_to_switch_on"] == ["UC66"]
    assert by["gst_portal"]["signals"]["months_without_gstr2b"] == ["2026-09", "2026-08", "2026-07"]
    summ = cs.summary(res)
    assert all(set(s) == {"connector", "strength", "vouchers", "months_without_gstr2b", "use_cases", "blocked_use_cases"} for s in summ)
    assert "Flipkart" not in json.dumps(summ)                             # counts only for the server: no names, no amounts
    # connected -> no longer suggested; GSTR-2B present for the months -> not suggested
    (company / "state" / "connections.json").write_text(json.dumps({"connectors": {"flipkart": {"status": "connected"}}}))
    for m in ("2026-07", "2026-08", "2026-09"):
        p = company / "evidence" / "gstr2b" / m; p.mkdir(parents=True); (p / "x.json").write_text("{}")
    assert cs.run(CID)["suggestions"] == []


def test_connector_files_arrive_typed_and_feed_uc66(company):
    """The agent's copy of a connector folder (manifest with hint_type) is accepted without an AI reading and placed where UC66
    reads it; UC66 then finds the payout and the sales gap planted in the Flipkart files."""
    src = company / "evidence" / "_sources"; sid = "cx-flipkart"; dst = src / sid
    dst.mkdir(parents=True)
    orders = "order_item_id,order_date,dispatch_date,status,invoice_amount\n" + "".join(f"OI{m},2026-{m:02d}-09,2026-{m:02d}-10,DELIVERED,100000\n" for m in range(4, 11)) \
             + "OIX,2026-09-12,2026-09-12,DELIVERED,40000\nOIC,2026-09-12,,CANCELLED,999999\n"
    pays = "settlement_date,utr,bank_settlement_value\n" + "".join(f"2026-{m:02d}-20,UTR{m},95000\n" for m in range(4, 11)) + "2026-10-28,UTRX,30000\n"
    import hashlib
    man = {}
    for name, body in (("Flipkart_Orders_202610.csv", orders), ("Flipkart_Payments_x.csv", pays)):
        (dst / name).write_text(body)
        man[name] = {"size": len(body), "mtime": 1, "sha256": hashlib.sha256(body.encode()).hexdigest(), "original": name, "hint_type": "flipkart_reports", "hint_period": "2026-10"}
    (src / f"{sid}.manifest.json").write_text(json.dumps({"files": man}))
    (src / "sources.json").write_text(json.dumps({"sources": [{"id": sid, "label": "Flipkart (connected)", "connector": "flipkart"}]}))
    import evidence_intake as ei
    assert ei.scan(CID) == []                                             # nothing queued for the AI: the connector said what they are
    ei.apply(CID)
    files = json.loads((company / "evidence" / "intake" / "files.json").read_text())["files"].values()
    assert {f["status"] for f in files} == {"accepted"} and {f["method"] for f in files} == {"connector"}
    assert sorted(Path(p).name for p in (company / "evidence" / "flipkart").rglob("*.csv")) == ["Flipkart_Orders_202610.csv", "Flipkart_Payments_x.csv"]
    import common, run_usecases as RU, usecases as UCP
    R = common.rules(CID); R["use_cases"]["UC66"]["enabled"] = True
    D = RU.load(CID); F = RU.Findings(CID, R)
    UCP.discover()["UC66"].detect(D, F, UCP.Ctx(CID, R, {}))
    t = {r["rule_id_triggered"]: r for r in F.rows}
    assert t["UC66.sales_gap"]["amount_at_stake"] == 40000                # the cancelled order is left out
    assert t["UC66.payout_unbooked"]["amount_at_stake"] == 30000
    assert "UC66.receipt_unmatched" not in t                              # every booked payout matched by UTR
    assert F.status["UC66_missing"]["detail"].startswith("Missing: Flipkart returns report")


def test_run_summary_keeps_counts_only(tmp_path):
    from flowiq_engine import runner
    p = tmp_path / "companies" / "C" / "connectors"; p.mkdir(parents=True)
    (p / "suggestions.json").write_text(json.dumps({"suggestions": [{"connector": "amazon", "strength": "recommended", "reason": "Amazon ₹5,00,000",
        "signals": {"vouchers": 12, "ledgers": ["Amazon Seller Services"], "sales": 500000}, "use_cases": ["UC9"], "blocked_use_cases": []}]}))
    s = runner._suggestions(tmp_path, "C")
    assert s == [{"connector": "amazon", "strength": "recommended", "vouchers": 12, "months_without_gstr2b": 0, "use_cases": ["UC9"], "blocked_use_cases": []}]
    assert "connectors" in runner.RESULT_DIRS
