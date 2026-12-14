"""UC67 - Sales pipeline and deals: Zoho CRM connector files arrive typed, deals are matched to Tally customers (GSTIN, then
name), won deals are checked against the sales invoiced, pipeline hygiene findings per owner, and the dashboard's metrics file."""
import csv
import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

from flowiq_engine.settings import LEGACY

sys.path.insert(0, str(LEGACY / "scripts"))
CID = "_pytest_uc67"
CO = LEGACY / "companies" / CID


def _w(p: Path, rows: list[dict], cols=None):
    p.parent.mkdir(parents=True, exist_ok=True)
    cols = cols or (list(rows[0]) if rows else ["x"])
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols); w.writeheader(); w.writerows(rows)


def _csv(rows):
    import io
    b = io.StringIO(); w = csv.DictWriter(b, fieldnames=list(rows[0]), lineterminator="\n"); w.writeheader(); w.writerows(rows); return b.getvalue()


@pytest.fixture()
def company():
    shutil.rmtree(CO, ignore_errors=True)
    d = CO / "data"
    _w(d / "masters" / "groups.csv", [{"NAME": n, "PARENT": ""} for n in ("Sundry Debtors", "Sales Accounts", "Bank Accounts")])
    _w(d / "masters" / "ledgers.csv", [{"NAME": n, "PARENT": p, "OPENINGBALANCE": "0", "PARTYGSTIN": g} for n, p, g in
                                       (("Acme Industries Pvt Ltd", "Sundry Debtors", "09AAACA1234A1Z5"), ("Beta Traders", "Sundry Debtors", ""),
                                        ("Sales", "Sales Accounts", ""), ("HDFC Bank", "Bank Accounts", ""))])
    V, L = [], []
    def v(k, date, base, party, lines):
        V.append({"voucher_key": k, "VOUCHERNUMBER": k, "VOUCHERTYPENAME": base, "BASETYPE": base, "PARTYLEDGERNAME": party, "REFERENCE": "",
                  "NARRATION": "", "txn_date": date, "ISCANCELLED": "No", "ISOPTIONAL": "No", "total_debit": str(sum(-a for _, a in lines if a < 0)), "is_active": "True"})
        for i, (led, a) in enumerate(lines, 1):
            L.append({"voucher_key": k, "line_seq": i, "ledger": led, "amount": a, "txn_date": date, "BASETYPE": base, "VOUCHERTYPENAME": base, "PARTYLEDGERNAME": party, "is_active": "True"})
    v("S1", "2026-09-20", "Sales", "Acme Industries Pvt Ltd", [("Acme Industries Pvt Ltd", -300000), ("Sales", 300000)])
    v("R1", "2026-10-31", "Receipt", "Acme Industries Pvt Ltd", [("HDFC Bank", -300000), ("Acme Industries Pvt Ltd", 300000)])
    t = d / "transactions" / "FY" / "all"
    _w(t / "vouchers.csv", V); _w(t / "voucher_lines.csv", L)
    for n in ("bill_allocations", "inventory_lines", "gst_lines"): _w(t / f"{n}.csv", [])
    b = d / "balances" / "2026-10-31"
    _w(b / "trial_balance.csv", [{"ledger": "Sales", "PARENT": "Sales Accounts", "primary_group": "Sales Accounts", "opening": 0, "dr": 0, "cr": 0, "closing": 0}])
    for n in ("bills_receivable", "bills_payable"):
        (b / f"{n}.csv").write_text("party,bill_ref,bill_date,due_date,due_basis,overdue_days,outstanding,source,as_on\n")
    (b / "stock_summary.csv").write_text("item,closing_qty,closing_value\n")
    (d / "masters" / "stock_items.csv").write_text("NAME\n"); (d / "masters" / "bills_raw_latest.csv").write_text("NAME,PARENT,BILLDATE,OPENINGBALANCE,BILLCREDITPERIOD\n")
    (CO / "state").mkdir(parents=True, exist_ok=True)
    (CO / "state" / "sync_state.json").write_text(json.dumps({"last_good_sync": "2026-10-31"}))
    import common; common._RULES.clear()
    yield CO
    shutil.rmtree(CO, ignore_errors=True)
    shutil.rmtree(LEGACY / "config" / "companies" / CID, ignore_errors=True)


def deal(i, name, acc, acc_id, stage, amount, closing, owner="Asha", email="asha@acme.example", created="2026-06-01T10:00:00+05:30",
         modified="2026-09-01T10:00:00+05:30", activity=""):
    return {"id": i, "deal_name": name, "account_id": acc_id, "account_name": acc, "owner_id": "U", "owner_name": owner, "owner_email": email, "stage": stage,
            "pipeline": "Standard", "amount": amount, "currency": "INR", "exchange_rate": "1", "probability": "", "expected_revenue": "", "closing_date": closing,
            "created_time": created, "modified_time": modified, "last_activity_time": activity, "lead_source": "", "type": ""}


FILES = {
    "deals.csv": _csv([
        deal("D1", "Acme plant order", "ACME Industries", "A1", "Closed Won", "300000", "2026-09-15"),
        deal("D2", "Beta annual contract", "Beta Traders", "A2", "Closed Won", "500000", "2026-09-01"),
        deal("D3", "Gamma pilot", "Gamma Ltd", "A3", "Closed Won", "200000", "2026-08-10"),
        deal("D4", "Acme spares", "ACME Industries", "A1", "Closed Won", "50000", "2026-10-25"),
        deal("D5", "Acme expansion", "ACME Industries", "A1", "Negotiation", "100000", "2026-10-01"),
        deal("D6", "Delta rollout", "Delta Corp", "A4", "Proposal", "800000", "2026-12-31", owner="Ravi", email="ravi@acme.example", activity="2026-09-01T10:00:00+05:30"),
        deal("D7", "Epsilon enquiry", "", "", "Qualification", "", "2027-01-31", owner="Ravi", email="ravi@acme.example", modified="2026-11-10T10:00:00+05:30"),
        deal("D8", "Zeta tender", "Zeta", "A6", "Closed Lost", "400000", "2026-09-30"),
    ]),
    "accounts.csv": _csv([{"id": "A1", "account_name": "ACME Industries", "gstin": "09AAACA1234A1Z5", "owner_name": "Asha", "industry": "", "billing_state": "UP", "modified_time": ""},
                          {"id": "A2", "account_name": "Beta Traders", "gstin": "", "owner_name": "Asha", "industry": "", "billing_state": "", "modified_time": ""}]),
    "stages.csv": _csv([{"stage": s, "sequence": n, "probability": p, "forecast_type": t} for n, (s, p, t) in enumerate(
        (("Qualification", 10, "Open"), ("Proposal", 50, "Open"), ("Negotiation", 75, "Open"), ("Closed Won", 100, "Closed Won"), ("Closed Lost", 0, "Closed Lost")), 1)]),
    "stage_log.csv": _csv([{"deal_id": "D6", "stage": "Proposal", "since": "2026-09-01T10:00:00"}, {"deal_id": "D5", "stage": "Negotiation", "since": "2026-11-01T10:00:00"}]),
}


def test_crm_files_arrive_typed_and_uc67_finds_what_is_planted(company):
    src = company / "evidence" / "_sources"; sid = "cx-zoho_crm"; dst = src / sid
    dst.mkdir(parents=True)
    man = {}
    for name, body in FILES.items():
        (dst / name).write_text(body)
        man[name] = {"size": len(body), "mtime": 1, "sha256": hashlib.sha256(body.encode()).hexdigest(), "original": name, "hint_type": "crm_records"}
    (src / f"{sid}.manifest.json").write_text(json.dumps({"files": man}))
    (src / "sources.json").write_text(json.dumps({"sources": [{"id": sid, "label": "Zoho CRM (connected)", "connector": "zoho_crm"}]}))
    import evidence_intake as ei
    assert ei.scan(CID) == []
    ei.apply(CID)
    assert sorted(p.name for p in (company / "evidence" / "crm").rglob("*.csv")) == sorted(FILES)

    import common, run_usecases as RU, usecases as UCP
    R = common.rules(CID); R["use_cases"]["UC67"]["enabled"] = True; R["use_cases"]["UC67"]["thresholds"]["as_of"] = "2026-11-15"
    D = RU.load(CID); F = RU.Findings(CID, R)
    assert UCP.discover()["UC67"].detect(D, F, UCP.Ctx(CID, R, {})) == ""
    by = {}
    for r in F.rows: by.setdefault(r["rule_id_triggered"], []).append(r)
    won = {r["party"]: r for r in by["UC67.won_not_invoiced"]}
    assert set(won) == {"Beta Traders", "Gamma Ltd"}                       # Acme D1 invoiced (matched by GSTIN); D4 not due yet
    assert won["Beta Traders"]["amount_at_stake"] == 500000 and won["Beta Traders"]["severity"] == "high"
    assert "No customer ledger" in won["Gamma Ltd"]["evidence_summary"]
    assert "UC67.partial_invoicing" not in by
    assert [r["party"] for r in by["UC67.overdue_open"]] == ["Asha"] and by["UC67.overdue_open"][0]["amount_at_stake"] == 100000
    assert [r["party"] for r in by["UC67.stuck_open"]] == ["Ravi"]          # D6: 75 days in Proposal
    assert [r["amount_at_stake"] for r in by["UC67.inactive_large"]] == [800000]
    assert by["UC67.incomplete"][0]["title"].startswith("1 open deals")
    assert "owner_email=ravi@acme.example" in by["UC67.stuck_open"][0]["extra"]

    m = json.loads((company / "reports" / "sales_pipeline.json").read_text())
    t = m["totals"]
    assert t["open_deals"] == 3 and t["open_value"] == 900000 and t["weighted_value"] == 75000 + 400000
    assert t["win_rate_pct"] == 80.0 and t["overdue_deals"] == 1 and t["stuck_deals"] == 1
    assert [s["stage"] for s in m["by_stage"]] == ["Qualification", "Proposal", "Negotiation"]
    fc = {r["month"]: r for r in m["forecast"]}
    assert fc["2026-09"]["tally_sales"] == 300000 and fc["2026-09"]["won"] == 800000 and fc["2026-12"]["tally_sales"] is None
    dq = m["data_quality"]
    assert dq["no_amount"] == 1 and dq["accounts_matched"] == 2 and set(dq["accounts_unmatched"]) == {"Gamma Ltd", "Delta Corp", "Zeta"}

    # prepare: invoice task to the accountant with the deal owner copied; reminders go to the deal owner
    import action_engine as AE
    S = {"roles": {"accountant": {"name": "Neha", "email": "neha@acme.example"}}}
    class Fd:
        def __init__(s, d): s.__dict__.update(d)
    sub = lambda f, k: dict(x.split("=", 1) for x in f.extra.split(";") if "=" in x).get(k, "")
    x = {"sub": sub, "co": "Acme", "inr": common.inr, "C": {}, "S": S, "role": AE.role, "party_rcpt": AE.party_rcpt, "D": D, "cid": CID}
    uc = UCP.discover()["UC67"]
    A, checks, why = uc.prepare(Fd(won["Beta Traders"]), x)
    assert A["recipients"][0]["address"] == "neha@acme.example" and A["cc"][0]["address"] == "asha@acme.example"
    assert A["table"]["rows"][0][0] == "Beta annual contract"
    A, _, _ = uc.prepare(Fd(by["UC67.stuck_open"][0]), x)
    assert A["recipients"][0] == {"name": "Ravi", "address": "ravi@acme.example", "kind": "internal", "role": "deal_owner", "status": "Confirmed"}


def test_no_crm_data_is_reported_missing(company):
    import common, run_usecases as RU, usecases as UCP
    R = common.rules(CID); R["use_cases"]["UC67"]["enabled"] = True
    D = RU.load(CID); F = RU.Findings(CID, R)
    assert UCP.discover()["UC67"].detect(D, F, UCP.Ctx(CID, R, {})).startswith("Not applicable")
    assert F.status["UC67_missing"]["what"] == "CRM deals" and F.rows == []
