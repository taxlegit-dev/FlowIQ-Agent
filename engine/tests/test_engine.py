import base64
import io
import json
import os
import py_compile
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml

from flowiq_engine import bundle, crypto
from flowiq_engine.ai.client import AIError, Claude
from flowiq_engine.ai.schemas import ReviewOut
from flowiq_engine.ai.tasks import CompanyView, ReviewPolicy, classify_penalty_ledgers, review_findings
from flowiq_engine.runner import JobError, JobRequest, _apply_activation, _check_url, _prepare_tree
from flowiq_engine.security import AuthError, sign, verify
from flowiq_engine.settings import LEGACY

SECRET = "s" * 40


def test_signature_roundtrip_and_rejections():
    ts, body = str(int(time.time())), b'{"a":1}'
    verify(SECRET, ts, sign(SECRET, ts, body), body)
    with pytest.raises(AuthError):
        verify(SECRET, ts, sign(SECRET, ts, body), b'{"a":2}')
    with pytest.raises(AuthError):
        verify(SECRET, str(int(time.time()) - 1000), sign(SECRET, ts, body), body)
    with pytest.raises(AuthError):
        verify("short", ts, "x", body)


def test_crypto_roundtrip_and_aad():
    k = os.urandom(32)
    blob = crypto.encrypt(k, b"data", b"job1")
    assert crypto.decrypt(k, blob, b"job1") == b"data"
    with pytest.raises(Exception):
        crypto.decrypt(k, blob, b"job2")
    with pytest.raises(ValueError):
        crypto.key_from_b64(base64.b64encode(b"short").decode())


def _tar(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in entries:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def test_bundle_blocks_traversal_and_foreign_paths(tmp_path):
    ok = _tar([("companies/A/data/x.csv", b"1")])
    assert bundle.unpack(ok, tmp_path, ("companies/A/",), 10_000) == 1
    for bad in ("../evil", "/etc/passwd", "companies/B/x", "companies/A/../../x"):
        with pytest.raises(ValueError):
            bundle.unpack(_tar([(bad, b"1")]), tmp_path, ("companies/A/",), 10_000)
    with pytest.raises(ValueError):
        bundle.unpack(_tar([("companies/A/big", b"x" * 100)]), tmp_path, ("companies/A/",), 10)


def test_bundle_pack_roundtrip(tmp_path):
    (tmp_path / "companies/A/findings").mkdir(parents=True)
    (tmp_path / "companies/A/findings/f.csv").write_text("a")
    data = bundle.pack(tmp_path, ["companies/A/findings", "companies/A/missing"])
    out = tmp_path / "out"
    assert bundle.unpack(data, out, ("companies/A/",), 1000) == 1


def test_storage_url_allowlist(monkeypatch):
    monkeypatch.setenv("FLOWIQ_STORAGE_HOSTS", ".amazonaws.com")
    _check_url("https://bucket.s3.ap-south-1.amazonaws.com/x?sig=1")
    for bad in ("http://bucket.s3.amazonaws.com/x", "https://evil.com/x", "https://amazonaws.com.evil.com/x"):
        with pytest.raises(JobError):
            _check_url(bad)
    # Local MinIO / S3 emulator support
    monkeypatch.setenv("FLOWIQ_STORAGE_HOSTS", ".amazonaws.com,localhost,127.0.0.1,minio")
    _check_url("http://localhost:9000/flowiq-transfer/x?sig=1")
    _check_url("http://127.0.0.1:9000/flowiq-transfer/x?sig=1")
    _check_url("http://minio:9000/flowiq-transfer/x?sig=1")


def test_legacy_scripts_compile():
    for p in (LEGACY / "scripts").rglob("*.py"):
        py_compile.compile(str(p), doraise=True)


def test_activation_overlay(tmp_path):
    req = JobRequest(job_id="0" * 8 + "-0000-0000-0000-" + "0" * 12, company_key="ACME", tally_name="ACME",
                     bundle_url="https://x.amazonaws.com/a", result_url="https://x.amazonaws.com/b", key_b64="")
    _prepare_tree(tmp_path, req)
    _apply_activation(tmp_path, "ACME", ["UC1", "UC6"])
    ucs = yaml.safe_load((tmp_path / "config/companies/ACME/rules.yaml").read_text())["use_cases"]
    assert ucs["UC1"]["enabled"] and ucs["UC6"]["enabled"] and not ucs["UC2"]["enabled"]
    assert yaml.safe_load((tmp_path / "config/companies.yaml").read_text())["companies"][0]["tally_name"] == "ACME"


class FakeMessages:
    """Scripted Claude: returns the queued responses in order and records requests."""

    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def create(self, **kw):
        self.calls.append(kw)
        return self.responses.pop(0)


def tool_use(name, inp, i="t1"):
    return NS(content=[NS(type="tool_use", id=i, name=name, input=inp)], stop_reason="tool_use")


def test_client_tool_loop_then_valid_submit():
    msgs = FakeMessages([
        tool_use("echo", {"x": 1}),
        tool_use("submit", {"decisions": [{"finding_id": "F1", "decision": "keep", "reason": "Bill 101 unpaid 90 days past due", "confidence": 0.9}]}, "t2"),
    ])
    c = Claude("", client=NS(messages=msgs))
    tools = {"echo": ("echo", {"type": "object", "properties": {}}, lambda a: a)}
    out = c.run("finding_review", {"findings": []}, ReviewOut, "m", tools=tools)
    assert out.decisions[0].decision == "keep"
    assert msgs.calls[0]["system"][0]["cache_control"] == {"type": "ephemeral"}


def test_client_rejects_invalid_then_gives_up():
    bad = {"decisions": [{"finding_id": "F1", "decision": "maybe", "reason": "x", "confidence": 2}]}
    msgs = FakeMessages([tool_use("submit", bad), tool_use("submit", bad), tool_use("submit", bad)])
    with pytest.raises(AIError):
        Claude("", client=NS(messages=msgs)).run("finding_review", {}, ReviewOut, "m")


def test_review_gate_and_missing_ids(tmp_path):
    items = [{"finding_id": f, "amount_at_stake": a, "party": {"name": "P"}} for f, a in (("F1", 500), ("F2", 500000), ("F3", 10), ("F4", 1))]
    sub = {"decisions": [
        {"finding_id": "F1", "decision": "drop", "reason": "Advance and balance payment, not a duplicate", "confidence": 0.95},
        {"finding_id": "F2", "decision": "drop", "reason": "Credit note CN-7 adjusts the full bill amount", "confidence": 0.95},
        {"finding_id": "F3", "decision": "drop", "reason": "Rent is a recurring fixed bill every month", "confidence": 0.4},
        {"finding_id": "X9", "decision": "keep", "reason": "Not part of this group at all really", "confidence": 0.9}]}
    c = Claude("", client=NS(messages=FakeMessages([tool_use("submit", sub)])))
    res = review_findings(c, CompanyView(tmp_path, "A"), items, ReviewPolicy(0.7, 100000), time.time() + 60)
    by = {d["finding_id"]: d for d in res.record}
    assert by["F1"]["decision"] == "drop"                               # confident, small: cleared with its reason
    # uncertain or large drops are never silently cleared: they become "Check first" actions for the owner to send or dismiss
    assert by["F2"]["decision"] == "keep" and by["F2"]["check"] and "Check first" in by["F2"]["reason"]
    assert by["F3"]["decision"] == "keep" and by["F3"]["check"] and "40% sure" in by["F3"]["reason"]
    assert not res.needs_owner and res.unreviewed == ["F4"]


def test_review_skips_after_deadline(tmp_path):
    c = Claude("", client=NS(messages=FakeMessages([])))
    res = review_findings(c, CompanyView(tmp_path, "A"), [{"finding_id": "F1", "party": {}}], ReviewPolicy(), time.time() - 1)
    assert res.unreviewed == ["F1"] and not res.record


def test_penalty_selection_limited_to_real_ledgers():
    c = Claude("", client=NS(messages=FakeMessages([tool_use("submit", {"selected": ["Interest on TDS", "Invented"], "unclear": ["Interest"]})])))
    out = classify_penalty_ledgers(c, {"new": [{"ledger": "Interest on TDS"}, {"ledger": "Interest"}], "current": []})
    assert out.selected == ["Interest on TDS"] and out.unclear == ["Interest"]


def test_company_view_tools(tmp_path):
    base = tmp_path / "companies/A"
    (base / "data/transactions/2026-27/2026-10").mkdir(parents=True)
    (base / "data/transactions/2026-27/2026-10/vouchers.csv").write_text("VOUCHERNUMBER,REFERENCE,voucher_key,NARRATION\n101,INV-1,k1,hello\n")
    (base / "evidence").mkdir()
    (base / "evidence/evidence_index.csv").write_text("type,file,party,refs,status\ninvoice,companies/A/evidence/a.txt,P,101,ok\n")
    (base / "evidence/a.txt").write_text("invoice 101 text")
    v = CompanyView(tmp_path, "A")
    assert v.get_vouchers(["INV-1"])[0]["VOUCHERNUMBER"] == "101"
    assert v.party_documents("P")[0]["excerpt"] == "invoice 101 text"
    assert json.dumps(v.tools()["get_vouchers"][1])


def test_api_requires_signature(monkeypatch):
    from fastapi.testclient import TestClient
    import api.index as api
    c = TestClient(api.app)
    assert c.get("/healthz").json()["ok"]
    assert c.post("/v1/run", content=b"{}").status_code == 401


def test_company_rules_view_apply_reset_and_isolation():
    from flowiq_engine.rules import RulesError, RulesRequest, run
    v = run(RulesRequest(cmd="view", company_key="A"))
    paths = {r["path"]: r for r in v["rows"]}
    assert paths["global.materiality_floor"]["current"] == paths["global.materiality_floor"]["default"]
    assert "use_cases.UC6.thresholds.rcm_and_blocked_checks" in paths and any(p.startswith("use_cases.UC40.") for p in paths)
    a = run(RulesRequest(cmd="apply", company_key="A", changes=[
        {"path": "global.materiality_floor", "value": "25,000"}, {"path": "use_cases.UC7.thresholds.open_po_checks", "value": "yes"}]))
    assert not a["errors"] and yaml.safe_load(a["rules_yaml"])["global"]["materiality_floor"] == 25000
    bad = run(RulesRequest(cmd="apply", company_key="A", rules_yaml=a["rules_yaml"], changes=[
        {"path": "global.materiality_floor", "value": "abc"}, {"path": "global.not_a_rule", "value": "1"}]))
    assert bad["rules_yaml"] is None and len(bad["errors"]) == 2         # nothing saved when any value is wrong
    r = run(RulesRequest(cmd="apply", company_key="A", rules_yaml=a["rules_yaml"], changes=[{"path": "global.materiality_floor", "reset": True}]))
    assert "materiality_floor" not in (yaml.safe_load(r["rules_yaml"]).get("global") or {})
    other = run(RulesRequest(cmd="view", company_key="B"))                # another company: still the defaults
    assert not [x for x in other["rows"] if x["changed"]]
    prof = {"use_cases": {"UC3": {"outcome": "not_applicable", "why": "no goods are dispatched"}}}
    s = run(RulesRequest(cmd="apply", company_key="A", profile=prof, changes=[{"path": "applicability.UC3", "raw": False}]))
    assert yaml.safe_load(s["rules_yaml"])["applicability"]["UC3"] == "no goods are dispatched"
    with pytest.raises(RulesError):
        run(RulesRequest(cmd="view", company_key="A", rules_yaml="- not\n- a mapping\n"))


def _legacy(name):
    import importlib, sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "legacy" / "scripts"))
    return importlib.import_module(name)


def test_fifo_trim_applies_unallocated_receipts_to_oldest_bills():
    """Receipts posted On Account (not against bills) clear the oldest bills first, as Tally would on allocation."""
    ru = _legacy("run_usecases")
    bills = [("B1", 400, 1000.0), ("B2", 120, 500.0), ("B3", 10, 300.0)]
    kept, gap = ru.fifo_trim(bills, 700.0)            # bills total 1800, ledger says 700 is owed
    assert gap == 1100.0
    assert kept == [("B2", 120, 400.0), ("B3", 10, 300.0)]
    kept, gap = ru.fifo_trim(bills, 0.0)              # ledger is nil: nothing is overdue
    assert kept == [] and gap == 1800.0
    kept, gap = ru.fifo_trim(bills, 5000.0)           # ledger owes more than the bills: keep every bill as is
    assert gap == 0.0 and len(kept) == 3


def test_run_request_accepts_recheck_mode():
    from flowiq_engine.runner import JobRequest as RunRequest
    assert "recheck" in str(RunRequest.model_fields["mode"].annotation)


def _fu_tree(tmp_path, executed_days_ago=10, replies=None):
    import datetime as dt, json, shutil
    from pathlib import Path
    L = Path(__file__).resolve().parents[1] / "legacy"
    t = tmp_path / "tree"
    shutil.copytree(L / "scripts", t / "scripts"); shutil.copytree(L / "config", t / "config", ignore=shutil.ignore_patterns("companies"))
    (t / "config" / "companies.yaml").write_text("companies:\n  - tally_name: Any Company Pvt Ltd\n    enabled: true\n", encoding="utf-8")
    import yaml
    cid = next(iter(yaml.safe_load((t / "config" / "companies.yaml").read_text())["companies"]))["tally_name"]
    import sys; sys.path.insert(0, str(t / "scripts"))
    co = t / "companies"
    ex = (dt.date.today() - dt.timedelta(days=executed_days_ago)).isoformat() + "T10:00:00"
    return t, ex


def _run_fu(t, cid, acts, prep, replies=None):
    import json, subprocess, sys
    base = t / "companies" / cid
    for d in ("actions", "comms"): (base / d).mkdir(parents=True, exist_ok=True)
    (base / "actions" / "actions.json").write_text(json.dumps({"actions": acts}))
    (base / "actions" / "prepared_actions.json").write_text(json.dumps({"prepared": prep}))
    (base / "comms" / "replies_feed.json").write_text(json.dumps({"replies": replies or []}))
    p = subprocess.run([sys.executable, "scripts/followup_engine.py", cid], cwd=t, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr[-800:]
    return json.loads((base / "comms" / "comm_log.json").read_text())["actions"]


def _cid(t):
    import subprocess, sys
    return subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0,'scripts'); from common import companies_cfg; print(list(companies_cfg())[0])"],
                          cwd=t, capture_output=True, text=True).stdout.strip()


def test_followup_engine_drafts_from_rules(tmp_path):
    """No reply 10 days after a customer reminder: reminder 1 is drafted in the tone and with the copy the rules set, and a
    missing copy address is reported - nothing is sent. A promise moves the next step; a dispute stops the chain."""
    import datetime as dt
    t, ex = _fu_tree(tmp_path)
    cid = _cid(t)
    assert cid
    act = {"finding_id": "F1", "type": "reminder", "party": "Any Customer", "status": "Waiting for Tally confirmation", "executed_at": ex,
           "amount": 50000, "sent_to": ["ap@customer.example"], "subject": "Payment reminder", "use_case": "UC1"}
    prep = {"F1": {"action": {"type": "reminder", "party": "Any Customer", "amount": 50000, "subject": "Payment reminder",
                               "recipients": [{"name": "Any Customer", "address": "ap@customer.example", "kind": "party"}]}}}
    c = _run_fu(t, cid, [act], prep)["F1"]
    assert c["group"] == "customer_payment" and c["state"] == "draft_ready"
    d = c["draft"]
    assert d["stage"] == "reminder_1" and d["tone"] == "Firm reminder" and d["to"][0]["address"] == "ap@customer.example"
    assert d["cc"][0]["role"] == "sales_owner" and d["missing"] == [d["cc"][0]["name"]]       # no team address set: reported, not invented
    assert "Any Customer" in d["body"] and "{" not in d["subject"]
    later = (dt.date.today() + dt.timedelta(days=5)).isoformat()
    c = _run_fu(t, cid, [act], prep, [{"finding_id": "F1", "at": dt.date.today().isoformat() + "T09:00", "type": "promise", "text": "Will pay",
                                      "promise_date": later, "promise_amount": 50000}])["F1"]
    assert c["state"] == "promised" and c["draft"] is None
    c = _run_fu(t, cid, [act], prep, [{"finding_id": "F1", "at": dt.date.today().isoformat() + "T09:00", "type": "dispute", "text": "Rate is wrong"}])["F1"]
    assert c["state"] == "replied_review" and c["draft"] is None


def test_amazon_names_come_from_the_company_tally():
    """No company's godowns, bank or state are assumed: they are read from the company's own Tally data, or left blank."""
    import pandas as pd
    AO = _legacy("amazon_ops")
    D = {"inventory_lines": pd.DataFrame({"godown": ["Main Store", "Main Store", "FBA - BOM5", "Main Store"]}),
         "voucher_lines": pd.DataFrame({"voucher_key": ["v1", "v1", "v2"], "ledger": ["Amazon Payout Clearing", "Axis Current A/c", "Kotak OD"]}),
         "lp": {"Axis Current A/c": "Bank Accounts", "Kotak OD": "Bank Accounts", "Amazon Payout Clearing": "Current Assets"}}
    n = AO.tally_names(D, {})
    assert n == {"fba_godown": "FBA - BOM5", "own_godown": "Main Store", "bank_ledger": "Axis Current A/c", "home_state": ""}
    assert AO.tally_names(D, {"own_godown": "Godown 2"})["own_godown"] == "Godown 2"
    assert AO.tally_names({}, {})["fba_godown"] == ""
    AR = _legacy("amazon_recon")
    assert not any(AR.DEF[k] for k in ("bank_ledger", "fba_godown", "own_godown", "home_state"))


def test_amazon_reports_found_under_any_company_file_names(tmp_path):
    """Seller Central downloads are found by what they are, wherever the company saved them - not by a fixed folder layout."""
    AO = _legacy("amazon_ops")
    (tmp_path / "Nov downloads" / "ads").mkdir(parents=True)
    (tmp_path / "Nov downloads" / "ads" / "Sponsored Products Advertised product report - Nov 2026.csv").write_text("a,b\n1,2\n")
    (tmp_path / "restock-inventory-20261121.csv").write_text("a\n1\n")
    (tmp_path / "restock-inventory-20261114.csv").write_text("a\n0\n")
    (tmp_path / "Coupons Performance.csv").write_text("a\n1\n")
    assert AO.find(str(tmp_path), "ads_product").endswith("Advertised product report - Nov 2026.csv")
    assert AO.find(str(tmp_path), "restock").endswith("20261121.csv")          # the latest by the date in the name
    assert AO.find(str(tmp_path), "coupons") and AO.find(str(tmp_path), "deals") is None
    assert AO.find(str(tmp_path), "claims") is None                              # not there: reported as Missing, never assumed


def test_one_reporting_date_for_overdue_days(tmp_path):
    """UC1, the snapshot, the first message and the follow-up drafts all measure overdue days at the same reporting date:
    by default the date Tally was last read; per company the last voucher date, today or a fixed date."""
    import datetime as dt, json
    t, ex = _fu_tree(tmp_path)
    cid = _cid(t)
    st = t / "companies" / cid / "state"; st.mkdir(parents=True, exist_ok=True)
    (st / "sync_state.json").write_text(json.dumps({"last_good_sync": "2026-11-20T18:05:00", "latest_voucher_date": "2026-11-18"}))
    import subprocess, sys
    def rd(settings=None):
        cfg = t / "config" / "companies" / cid; cfg.mkdir(parents=True, exist_ok=True)
        (cfg / "settings.json").write_text(json.dumps(settings or {}))
        return subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0,'scripts'); from common import reporting_date; print(reporting_date({cid!r}).date())"],
                              cwd=t, capture_output=True, text=True).stdout.strip()
    assert rd() == "2026-11-20"                                   # the date Tally was read
    assert rd({"reporting_date": "latest_voucher"}) == "2026-11-18"
    assert rd({"reporting_date": "2026-03-31"}) == "2026-03-31"
    assert rd({"reporting_date": "today"}) == dt.date.today().isoformat()
    rd()
    act = {"finding_id": "F1", "type": "reminder", "party": "Any Customer", "status": "Waiting for Tally confirmation", "executed_at": ex,
           "amount": 1000, "sent_to": ["ap@customer.example"], "subject": "Payment reminder", "use_case": "UC1"}
    prep = {"F1": {"action": {"type": "reminder", "party": "Any Customer", "amount": 1000, "subject": "Payment reminder",
                               "table": {"columns": ["Bill", "Bill date", "Due date", "Days overdue", "Amount ₹"], "rows": [["B1", "2026-09-01", "2026-10-01", 3, "1,000"]]},
                               "recipients": [{"name": "Any Customer", "address": "ap@customer.example", "kind": "party"}]}}}
    d = _run_fu(t, cid, [act], prep)["F1"]["draft"]
    assert "(50 days overdue as of 20-Nov-2026)" in d["body"]       # 1 Oct -> 20 Nov, the same days UC1 shows for this bill
    import pandas as pd
    common = _legacy("common")
    b = common.overdue_as_of(pd.DataFrame({"due_date": ["2026-10-01", ""]}), at="2026-11-20")
    assert b["overdue_days"].iloc[0] == 50 and pd.isna(b["overdue_days"].iloc[1])   # no due date stays Missing


def test_positions_one_receivables_figure(tmp_path):
    """The Overview, the daily history and the reports age the same open bills: On Account credit is set against the oldest
    bills first, bills are capped at the ledger balance, and a bill with no due date is shown as missing terms, never overdue."""
    import json, subprocess, sys
    t, _ = _fu_tree(tmp_path)
    cid = _cid(t)
    st = t / "companies" / cid / "state"; st.mkdir(parents=True, exist_ok=True)
    (st / "sync_state.json").write_text(json.dumps({"last_good_sync": "2026-11-20T18:05:00"}))
    snap = t / "companies" / cid / "data" / "balances" / "20261120"; snap.mkdir(parents=True, exist_ok=True)
    (snap / "bills_receivable.csv").write_text(
        "party,bill_ref,bill_date,due_date,outstanding\n"
        "Alpha,A1,2026-08-01,2026-08-31,1000\nAlpha,A2,2026-10-01,2026-10-31,2000\n"      # ledger 2,500: 500 credit goes to A1 (oldest)
        "Beta,B1,2026-11-01,2026-12-01,3000\n"                                             # not yet due
        "Gamma,G1,2026-09-01,,400\n"                                                       # no due date in Tally
        "Delta,D1,2026-07-01,2026-07-31,900\n")                                            # ledger settled: nothing open
    (snap / "trial_balance.csv").write_text(
        "ledger,primary_group,closing\nAlpha,Sundry Debtors,-2500\nBeta,Sundry Debtors,-3000\nGamma,Sundry Debtors,-400\nDelta,Sundry Debtors,0\n")
    code = ("import sys, json; sys.path.insert(0,'scripts'); import positions; "
            f"print(json.dumps(positions.ageing({cid!r})))")
    r = subprocess.run([sys.executable, "-c", code], cwd=t, capture_output=True, text=True)
    a = json.loads(r.stdout.strip().splitlines()[-1])
    b = {x["bucket"]: x["amount"] for x in a["buckets"]}
    assert a["billwise_open"] == 5900 and a["ledger_total"] == 5900            # 500 + 2,000 + 3,000 + 400
    assert a["overdue"] == 2500                                                 # A1 500 (81 days) + A2 2,000 (20 days)
    assert b["Not due"] == 3000 and a["no_terms"] == 400 and a["over_60"] == 500
    assert [x["party"] for x in a["top_overdue"]] == ["Alpha"] and a["top_overdue"][0]["oldest_days"] == 81


def _intake_tree(tmp_path):
    """A company with two customers in Tally and one folder added in the agent (any name), holding: a contact list with its
    own headings, a password column and one bad row; a GSTR-2B download; a note FlowIQ does not use."""
    import json, hashlib
    t, _ = _fu_tree(tmp_path)
    cid = _cid(t)
    base = t / "companies" / cid
    (base / "data" / "masters").mkdir(parents=True)
    (base / "data" / "masters" / "groups.csv").write_text("NAME,PARENT\nSundry Debtors,\nSundry Creditors,\n")
    (base / "data" / "masters" / "ledgers.csv").write_text("NAME,PARENT\nAlpha Traders Pvt Ltd,Sundry Debtors\nBeta Exports LLP,Sundry Debtors\n")
    src = base / "evidence" / "_sources" / "abc123def456"
    (src / "misc").mkdir(parents=True)
    files = {
        "misc/people.csv": "Customer,E-mail ID,Cell,Portal Password\nAlpha Traders Pvt Ltd,ap@alpha.example,9876543210,hunter2\nBeta Exports LLP,not-an-email,,x\n",
        "2b.json": json.dumps({"data": {"rtnprd": "032026", "docdata": {"b2b": []}}}),
        "misc/note.txt": "Lunch menu for the team outing next week.",
    }
    man = {}
    for rel, txt in files.items():
        (src / rel).write_text(txt, encoding="utf-8")
        man[rel] = {"size": len(txt.encode()), "mtime": 1.0, "sha256": hashlib.sha256(txt.encode()).hexdigest(), "original": "D:\\\\Any\\\\" + rel}
    (base / "evidence" / "_sources" / "sources.json").write_text(json.dumps({"sources": [{"id": "abc123def456", "label": "Anything", "path": "D:\\\\Any"}]}))
    (base / "evidence" / "_sources" / "abc123def456.manifest.json").write_text(json.dumps({"files": man}))
    return t, cid, base, man


class ByFile(FakeMessages):
    """Answers by the file in the request (the files are read in parallel, so in no fixed order)."""

    def __init__(self, by_name):
        super().__init__([])
        self.by_name = by_name

    def create(self, **kw):
        self.calls.append(kw)
        txt = kw["messages"][0]["content"]
        return next(tool_use("submit", v) for k, v in self.by_name.items() if f'"file_name": "{k}"' in txt)


def test_documents_from_any_folder_classified_checked_and_traced(tmp_path):
    """Contacts are recognised by content (not name), mapped, checked row by row; the password column never leaves; a bad row
    is flagged, not used; the GSTR-2B is recognised by its structure and placed for UC6; an unrelated file is held; every
    value keeps its source file and row. A second run reads nothing again."""
    import json
    from flowiq_engine.runner import _intake
    t, cid, base, man = _intake_tree(tmp_path)
    contacts = {"type": "contacts", "confidence": 0.95, "reasons": "Party names with email and mobile columns",
                "mapping": [{"field": "party", "header": "Customer", "confidence": 0.95}, {"field": "email", "header": "E-mail ID", "confidence": 0.95},
                            {"field": "mobile", "header": "Cell", "confidence": 0.9}]}
    unknown = {"type": "unknown", "confidence": 0.1, "reasons": "A lunch menu, not a business document"}
    msgs = ByFile({"people.csv": contacts, "note.txt": unknown})
    c = Claude("", client=NS(messages=msgs))
    out = _intake(t, cid, c, time.time() + 120)
    sent = json.dumps([m["messages"] for m in msgs.calls])
    assert "hunter2" not in sent and "Portal Password" not in sent                 # secret column never sent
    st = json.loads((base / "evidence" / "intake" / "files.json").read_text())["files"]
    by = {v["name"]: v for v in st.values()}
    assert by["people.csv"]["status"] == "accepted" and by["people.csv"]["rows_ok"] == 1 and by["people.csv"]["rows_flagged"] == 1
    ex = (t / by["people.csv"]["extracted"]).read_text()
    assert "hunter2" not in ex and "Alpha Traders Pvt Ltd" in ex and "fiq_source_row" in ex and "people.csv" in ex
    assert by["2b.json"]["type"] == "gstr2b" and by["2b.json"]["method"] == "structure" and by["2b.json"]["period"] == "2026-03"
    assert list((base / "evidence" / "gstr2b" / "2026-03").iterdir())                                  # placed where UC6 reads
    assert by["note.txt"]["status"] == "held"
    reg = (base / "evidence" / "contact_registers.csv").read_text()
    assert "ap@alpha.example" in reg and "not-an-email" not in reg                                     # only checked rows
    idx = (base / "evidence" / "evidence_index.csv").read_text()
    assert "D:\\\\Any\\\\misc/people.csv" in idx or "people.csv" in idx
    assert set(out["affected_use_cases"]) >= {"UC1", "UC6"}
    rv = json.loads((base / "evidence" / "intake" / "review.json").read_text())
    assert any(r["file"] == "note.txt" and r["status"] == "held" for r in rv["items"])
    assert any("email" in r["problem"] for r in rv["flagged_rows"])
    # second run: nothing new, nothing sent to the AI, nothing affected
    msgs2 = FakeMessages([])
    out2 = _intake(t, cid, Claude("", client=NS(messages=msgs2)), time.time() + 120)
    assert not msgs2.calls and not out2["affected_use_cases"]


def test_document_needs_confirmation_then_owner_confirms(tmp_path):
    """70% sure: held for review, not used. The owner confirms it: used from the next run, without asking the AI again."""
    import json
    from flowiq_engine.runner import _intake
    t, cid, base, man = _intake_tree(tmp_path)
    maybe = {"type": "contacts", "confidence": 0.7, "reasons": "Looks like a contact list but the headings are unusual",
             "mapping": [{"field": "party", "header": "Customer", "confidence": 0.8}, {"field": "email", "header": "E-mail ID", "confidence": 0.8}]}
    unknown = {"type": "unknown", "confidence": 0.1, "reasons": "A lunch menu, not a business document"}
    _intake(t, cid, Claude("", client=NS(messages=ByFile({"people.csv": maybe, "note.txt": unknown}))), time.time() + 120)
    st = json.loads((base / "evidence" / "intake" / "files.json").read_text())["files"]
    sha = next(k for k, v in st.items() if v["name"] == "people.csv")
    assert st[sha]["status"] == "review" and "70% sure" in st[sha]["reasons"]
    assert "ap@alpha.example" not in (base / "evidence" / "contact_registers.csv").read_text()
    (base / "evidence" / "intake" / "overrides.json").write_text(json.dumps({sha: {"type": "contacts", "by": "Owner", "at": "2999-01-01T00:00:00"}}))
    msgs = FakeMessages([])
    out = _intake(t, cid, Claude("", client=NS(messages=msgs)), time.time() + 120)
    st = json.loads((base / "evidence" / "intake" / "files.json").read_text())["files"]
    assert not msgs.calls and st[sha]["status"] == "accepted" and st[sha]["method"] == "owner"
    assert "ap@alpha.example" in (base / "evidence" / "contact_registers.csv").read_text() and "UC1" in out["affected_use_cases"]

def test_group_mapping_custom_debtor_group():
    """A company's own debtor group under Current Assets (e.g. 'SUNDRY DEBTOR' with tower sub-groups) counts as Sundry
    Debtors only when the company maps it; without a mapping the grouping is Tally's own, as before."""
    import pandas as pd
    dc = _legacy("detect_changes")
    groups = pd.DataFrame({"NAME": ["SUNDRY DEBTOR", "TOWER 8", "Sundry Debtors", "Current Assets"],
                           "PARENT": ["Current Assets", "SUNDRY DEBTOR", "", ""]})
    ledgers = pd.DataFrame({"NAME": ["T8-PH4", "Alpha"], "PARENT": ["TOWER 8", "Sundry Debtors"]})
    assert dc.ledger_primary(ledgers, groups) == {"T8-PH4": "Current Assets", "Alpha": "Sundry Debtors"}
    lp = dc.ledger_primary(ledgers, groups, mapping={"sundry debtor": "sundry debtors"})       # case-insensitive both sides
    assert lp == {"T8-PH4": "Sundry Debtors", "Alpha": "Sundry Debtors"}


def test_fifo_open_items_receipts_settle_oldest_dues():
    """On Account books: debits are dues on their dates, credits settle the oldest first, an excess credit is an advance."""
    import pandas as pd
    ru = _legacy("run_usecases")
    d = pd.Timestamp
    post = [(d("2026-01-01"), -1000.0), (d("2026-02-01"), -1000.0), (d("2026-03-01"), -1000.0), (d("2026-02-15"), 1500.0)]
    items, adv = ru.fifo_open_items(post)
    assert items == [(d("2026-02-01"), 500.0), (d("2026-03-01"), 1000.0)] and adv == 0.0
    items, adv = ru.fifo_open_items([(d("2026-01-01"), 2500.0), (d("2026-02-01"), -1000.0)])    # paid in advance
    assert items == [] and adv == 1500.0
    items, _ = ru.fifo_open_items([(d("2026-02-01"), 300.0)], opening=-800.0, opening_date=d("2026-01-01"))
    assert items == [(d("2026-01-01"), 500.0)]
    assert ru.party_key("T8-PH4 (Repair Fund)", r"^(T\d+-\w+)") == ru.party_key("T8-PH4", r"^(T\d+-\w+)") == "T8-PH4"
    pat = r"^T\(?(\d+)\)?-([\w-]+?)(?:\s|$)"                     # 'T(3)-1404' and 'T3-1404 (Repair Fund)' are one flat
    assert ru.party_key("T(3)-1404", pat) == ru.party_key("T3-1404 (Repair Fund)", pat) == "3-1404"
    assert ru.party_key("T(1)-G-1", pat) == "1-G-1"
    assert ru.party_key("Alpha", "") == "Alpha"


def test_uc1_fifo_ages_on_account_dues_and_nets_a_flat():
    """UC1 with fifo_when_not_billwise: a flat's maintenance ledger (in advance) and repair-fund ledger (owed) are netted,
    the net is aged from the postings with the credit period, and a flat that is fully in advance raises nothing."""
    import pandas as pd
    ru = _legacy("run_usecases")
    d = pd.Timestamp
    lines = pd.DataFrame([
        ("T8-PH4 (Repair Fund)", "2026-04-01", -10000.0), ("T8-PH4 (Repair Fund)", "2026-07-01", -10000.0),
        ("T8-PH4", "2026-04-01", -3000.0), ("T8-PH4", "2026-04-10", 5000.0),                      # maintenance 2,000 in advance
        ("T1-101", "2026-04-01", -3000.0), ("T1-101", "2026-04-05", 4000.0)],                     # fully in advance
        columns=["ledger", "txn_date", "a"])
    lines["d"] = pd.to_datetime(lines["txn_date"])
    led = {"T8-PH4 (Repair Fund)": 20000.0, "T8-PH4": -2000.0, "T1-101": -1000.0}
    tb = pd.DataFrame({"ledger": list(led), "opening": [0, 0, 0], "period_from": ["2026-04-01"] * 3})
    D = {"trial_balance": tb, "L_live": lines, "asof": d("2026-09-30")}

    class F:
        R = {"global": {"materiality_floor": 1000}}
        def __init__(self): self.rows, self.status, self.suppressed = [], {}, {}
        def sev(self, *a, **k): return "high"
        def add(self, uc, title, stake, impact, rule, root, ev, evs, act, refs, **kw): self.rows.append((title, stake, refs, ev))
    f = F()
    U = {"fifo_when_not_billwise": True, "default_credit_days": 15, "party_key_pattern": r"^(T\d+-\w+)", "ageing_buckets": [30, 60, 90, 180]}
    covered = ru._uc1_fifo(D, f, U, led, set(), set(), lambda p: [])
    assert covered == set(led)
    assert len(f.rows) == 1
    title, stake, refs, ev = f.rows[0]
    assert stake == 18000.0 and refs == "UC1|fifo|T8-PH4"                # 20,000 owed less the 2,000 maintenance advance
    assert "oldest 167 days" in title                                    # 1 Apr + 15 days -> 30 Sep (2,000 left of it after netting)
    assert "first-in-first-out" in ev
    f2 = F(); ru._uc1_fifo(D, f2, dict(U, default_credit_days=None), led, set(), set(), lambda p: [])
    assert f2.rows == [] and "default_credit_days" in f2.status["UC1_fifo"]    # no credit period = not aged, said so

def test_step_subprocess_sees_the_engine_import_path(tmp_path, monkeypatch):
    """The use-case steps run in a child Python. Where the host installs the libraries in a folder that only the engine
    process knows about (Vercel), the child must still import them: it gets the engine's import path."""
    import sys
    from flowiq_engine import runner
    extra = tmp_path / "runtime_deps"; extra.mkdir()
    (extra / "flowiq_probe_mod.py").write_text("VALUE = 42\n", encoding="utf-8")
    monkeypatch.setattr(sys, "path", [str(extra)] + sys.path)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    (tmp_path / "probe.py").write_text("import flowiq_probe_mod; print(flowiq_probe_mod.VALUE)\n", encoding="utf-8")
    p = runner._py(tmp_path, "probe.py", timeout=60)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "42"

def test_review_spend_is_bounded_per_run(tmp_path, monkeypatch):
    """API credit: at most review_max_per_run findings are reviewed in one run (largest amount first, the rest stay pending
    for the next run), each review has at most review_max_turns rounds, and a tool answer is cut to tool_result_max_chars."""
    import dataclasses
    from flowiq_engine.ai import client as client_mod, tasks as tasks_mod
    monkeypatch.setattr(tasks_mod, "SETTINGS", dataclasses.replace(tasks_mod.SETTINGS, review_max_per_run=2, review_max_turns=3,
                                                                   review_concurrency=1))
    items = [{"finding_id": f, "amount_at_stake": a, "party": {"name": f"P{f}"}} for f, a in (("A", 10), ("B", 900), ("C", 50), ("D", 5))]
    reviewed = []

    class Msgs(FakeMessages):
        def create(self, **kw):
            self.calls.append(kw)
            fid = json.loads(kw["messages"][0]["content"].split("\n", 1)[1])["findings"][0]["finding_id"]
            reviewed.append(fid)
            return tool_use("submit", {"decisions": [{"finding_id": fid, "decision": "keep", "reason": "Overdue and unpaid per ledger", "confidence": 0.9}]})
    c = Claude("", client=NS(messages=Msgs([])))
    res = tasks_mod.review_findings(c, CompanyView(tmp_path, "A"), items, ReviewPolicy(0.7, 100000), time.time() + 60)
    assert sorted(reviewed) == ["B", "C"]                                 # the two largest only
    assert sorted(res.unreviewed) == ["A", "D"]                           # the rest wait for the next run
    assert {d["finding_id"] for d in res.record} == {"B", "C"}

    # max turns: a model that keeps calling tools is stopped after review_max_turns rounds (the last one forces submit)
    big = "x" * 50_000
    loop = FakeMessages([tool_use("peek", {}, i=f"t{i}") for i in range(2)] + [tool_use("submit", {"decisions": []})])
    c2 = Claude("", client=NS(messages=loop))
    c2.run("finding_review", {"findings": []}, ReviewOut, "m", tools={"peek": ("peek", {"type": "object", "properties": {}}, lambda a: big)},
           max_turns=3)
    assert len(loop.calls) == 3
    assert loop.calls[-1]["tool_choice"] == {"type": "tool", "name": "submit"}
    sent = [b["content"] for m in loop.calls[-1]["messages"] if isinstance(m["content"], list) for b in m["content"] if b.get("type") == "tool_result"][0]
    assert len(sent) <= client_mod.MAX_TOOL_RESULT <= 6000                 # a long tool answer is cut before it is sent back
