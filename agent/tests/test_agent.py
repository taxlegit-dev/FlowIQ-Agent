"""Agent tests: both Tally modes against a simulated TallyPrime, failure classification, secure storage, bundles, relay."""
import base64
import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWIQ_AGENT_HOME", str(tmp_path / "home"))
    import importlib
    from flowiq_agent import paths, secure_store, workspace
    importlib.reload(paths)
    for m in (secure_store, workspace):
        importlib.reload(m)
    yield tmp_path


COMPANIES = (b'<ENVELOPE><BODY><DATA><COLLECTION>'
             b'<COMPANY NAME="Vardhan Home &amp; Industrial"><NAME>Vardhan Home &amp; Industrial</NAME><BOOKSFROM>20260401</BOOKSFROM></COMPANY>'
             b'<COMPANY NAME="Kaveri Pumps"><NAME>Kaveri Pumps</NAME><BOOKSFROM>20250401</BOOKSFROM></COMPANY>'
             b'</COLLECTION></DATA></BODY></ENVELOPE>')


def fake_server(get_body: bytes, post_body: bytes):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _reply(self, b):
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            self._reply(get_body)

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self._reply(post_body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_validation():
    from flowiq_agent import tally
    assert tally.validate_host(" 192.168.1.20 ") == "192.168.1.20"
    assert tally.validate_host("Tally-Server.local") == "tally-server.local"
    assert tally.validate_port("") == 9000
    for bad in ("http://1.2.3.4", "host/path", "user@host", "bad_host!", "", "a b"):
        with pytest.raises(tally.TallyConfigError):
            tally.validate_host(bad)
    for bad in ("0", "70000", "abc"):
        with pytest.raises(tally.TallyConfigError):
            tally.validate_port(bad)
    with pytest.raises(tally.TallyConfigError):
        tally.endpoint("local", "192.168.1.5")
    assert tally.endpoint("server", "10.0.0.5", "9100").env() == {"TALLY_HOST": "10.0.0.5", "TALLY_PORT": "9100"}


def test_local_and_server_modes_list_companies():
    from flowiq_agent import tally
    srv = fake_server(b"<RESPONSE>TallyPrime Server is Running</RESPONSE>", COMPANIES)
    port = srv.server_address[1]
    local = tally.detect_local(port)
    assert local.ok and [c["name"] for c in local.companies] == ["Vardhan Home & Industrial", "Kaveri Pumps"]
    assert local.companies[0]["books_from"] == "2026-04-01"
    server = tally.probe(tally.endpoint("server", "127.0.0.1", port))
    assert server.ok and server.endpoint == {"mode": "server", "host": "127.0.0.1", "port": port}
    srv.shutdown()


def test_failure_classification():
    from flowiq_agent import tally
    assert tally.probe(tally.endpoint("server", "127.0.0.1", free_port())).code == "refused"
    assert tally.probe(tally.endpoint("server", "no-such-host.invalid", 9000)).code == "dns"
    other = fake_server(b"<html>router admin</html>", b"")
    assert tally.probe(tally.endpoint("server", "127.0.0.1", other.server_address[1])).code == "not_tally"
    other.shutdown()
    empty = fake_server(b"<RESPONSE>TallyPrime Server is Running</RESPONSE>", b"<ENVELOPE><BODY><DATA><COLLECTION></COLLECTION></DATA></BODY></ENVELOPE>")
    r = tally.probe(tally.endpoint("server", "127.0.0.1", empty.server_address[1]))
    assert r.code == "no_company" and r.fix
    empty.shutdown()


def test_public_address_needs_consent(monkeypatch):
    from flowiq_agent import tally
    monkeypatch.setattr(tally, "_resolve", lambda h, p: ["8.8.8.8"])
    assert tally.probe(tally.endpoint("server", "tally.example.com", 9000)).code == "public_address"
    assert tally.is_public(["192.168.0.4", "10.1.1.1"]) is False


def test_slow_server_times_out():
    from flowiq_agent import tally
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)                                  # accepts TCP but never answers HTTP
    r = tally.probe(tally.endpoint("server", "127.0.0.1", s.getsockname()[1]), http_timeout=0.5)
    assert r.code == "timeout"
    s.close()


def test_secure_store_roundtrip(home):
    from flowiq_agent import paths, secure_store
    paths.ensure()
    secure_store.save({"token": "abc", "tally": {"mode": "server", "host": "10.0.0.5", "port": 9000}})
    assert b"abc" not in paths.SECURE_FILE.read_bytes()
    assert secure_store.update(server="https://x.example")["tally"]["host"] == "10.0.0.5"


def test_bundle_roundtrip_and_tamper(tmp_path):
    from flowiq_agent import bundle
    (tmp_path / "companies/A/data").mkdir(parents=True)
    (tmp_path / "companies/A/data/v.csv").write_text("x")
    data, skipped = bundle.pack(tmp_path, ["companies/A/data"])
    key = os.urandom(32)
    enc = bundle.encrypt(key, data, b"job")
    out = tmp_path / "out"
    assert bundle.unpack(bundle.decrypt(key, enc, b"job"), out, ("companies/A/",)) == 1 and not skipped
    with pytest.raises(Exception):
        bundle.decrypt(key, enc[:-1] + bytes([enc[-1] ^ 1]), b"job")
    with pytest.raises(ValueError):
        bundle.unpack(data, out, ("companies/B/",))


def test_workspace_installs_connector_only(home):
    from flowiq_agent import paths, workspace
    ws = workspace.install()
    names = {p.name for p in (ws / "scripts").glob("*.py")}
    assert "tally_connector.py" in names and "run_usecases.py" not in names and "finding_review.py" not in names
    import yaml
    assert yaml.safe_load((ws / "config/rules.yaml").read_text())["use_cases"] == {}   # use-case rules stay on the server
    workspace.write_companies([{"tally_name": "Kaveri Pumps"}])
    workspace.set_tally_write("Kaveri_Pumps", True)
    assert workspace.tally_write_enabled() == ["Kaveri_Pumps"]


def test_relay_decide_and_reports(home):
    from flowiq_agent import relay, workspace
    workspace.install()
    base = workspace.company_dir("A")
    (base / "findings").mkdir(parents=True)
    (base / "findings/findings_latest.csv").write_text("finding_id,use_case,title,party,amount_at_stake\nF1,UC4,Dup,P,100\n")
    with pytest.raises(relay.RelayError):
        relay.handle("decide", {"company_key": "A", "finding_id": "F1", "decision": "drop", "reason": "short"}, {"A"}, None)
    relay.handle("decide", {"company_key": "A", "finding_id": "F1", "decision": "drop", "reason": "Advance plus balance, not a duplicate"}, {"A"}, None)
    assert json.loads((base / "review/owner_decisions.json").read_text())[0]["decision"] == "drop"
    with pytest.raises(relay.RelayError):
        relay.handle("overview", {"company_key": "B"}, {"A"}, None)
    (base / "reports").mkdir()
    (base / "reports/mis.pdf").write_bytes(b"%PDF")
    assert relay.handle("reports", {"company_key": "A"}, {"A"}, None)["files"][0]["path"] == "mis.pdf"
    assert base64.b64decode(relay.handle("report_file", {"company_key": "A", "path": "mis.pdf"}, {"A"}, None)["b64"]) == b"%PDF"
    with pytest.raises(relay.RelayError):
        relay.handle("report_file", {"company_key": "A", "path": "../findings/findings_latest.csv"}, {"A"}, None)


def test_company_key_matches_existing_scripts():
    from flowiq_agent import tally
    assert tally.company_key("Vardhan Home & Industrial Products Pvt. Ltd.") == "Vardhan_Home_Industrial_Products_Pvt._Ltd."


def test_job_bundle_upload_and_store(home):
    """run (without sync) uploads an encrypted bundle; store writes results back and clears applied owner decisions."""
    from flowiq_agent import bundle, jobs, workspace
    workspace.install()
    base = workspace.company_dir("A")
    (base / "data/masters").mkdir(parents=True)
    (base / "data/masters/ledgers.csv").write_text("NAME\nP\n")
    (base / "review").mkdir()
    (base / "review/owner_decisions.json").write_text(json.dumps([{"finding_id": "F1", "decision": "keep", "reason": "x" * 20}]))
    got = {}

    class Store(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_PUT(self):
            got["blob"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200); self.end_headers()
        def do_GET(self):
            b = got["result"]; self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Store)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/obj"
    events = []
    client = type("C", (), {"call": lambda self, m, p, b=None, **k: events.append(b["event"]) or {}})()
    key = os.urandom(32)
    job = {"id": "11111111-1111-1111-1111-111111111111", "type": "run", "company_key": "A", "tally_name": "A", "sync": False,
           "key_b64": base64.b64encode(key).decode(), "upload_url": url}
    jobs.execute(client, job, None, {})
    assert events == ["started", "uploaded"]
    plain = bundle.decrypt(key, got["blob"], job["id"].encode())
    assert bundle.unpack(plain, home / "chk", ("companies/A/",)) >= 2
    res_dir = home / "res"
    (res_dir / "companies/A/findings").mkdir(parents=True)
    (res_dir / "companies/A/findings/findings_latest.csv").write_text("finding_id\nF1\n")
    data, _ = bundle.pack(res_dir, ["companies/A/findings"])
    got["result"] = bundle.encrypt(key, data, job["id"].encode())
    jobs.execute(client, dict(job, type="store", download_url=url), None, {})
    assert events[-1] == "stored" and (base / "findings/findings_latest.csv").exists()
    assert not (base / "review/owner_decisions.json").exists()
    srv.shutdown()


def test_setup_page_guards(home):
    import urllib.error
    import urllib.request
    from flowiq_agent import setup_ui
    srv = setup_ui.serve(type("A", (), {"last_probe": {}, "client": lambda self: None})(), open_browser=False)
    base = f"http://127.0.0.1:{setup_ui.PORT}"
    assert urllib.request.urlopen(base + "/").status == 200
    req = urllib.request.Request(base + "/api/state", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 401
    token = srv.setup_url.split("#t=")[1]
    ok = urllib.request.Request(base + "/api/state", data=b"{}", method="POST", headers={"X-FlowIQ-Token": token})
    assert json.loads(urllib.request.urlopen(ok).read())["paired"] is False
    evil = urllib.request.Request(base + "/api/state", data=b"{}", method="POST", headers={"X-FlowIQ-Token": token, "Origin": "https://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as e2:
        urllib.request.urlopen(evil)
    assert e2.value.code == 403
    srv.shutdown()


def test_company_rules_are_per_company_and_guarded(home):
    from flowiq_agent import company_rules as cr
    from flowiq_agent import relay, workspace
    workspace.install()
    g = relay.handle("rules_get", {"company_key": "A"}, {"A", "B"}, None)
    assert g["rules_yaml"] == "" and g["profile"] is None
    text = "global:\n  materiality_floor: 25000\n"
    r = relay.handle("rules_put", {"company_key": "A", "rules_yaml": text, "base_sha": g["sha"], "changes": [], "by": "Owner"}, {"A", "B"}, None)
    assert cr.read_text("A") == text and cr.read_text("B") == ""          # the other company is untouched
    with pytest.raises(relay.RelayError):                                 # stale copy: refused
        relay.handle("rules_put", {"company_key": "A", "rules_yaml": "global: {}\n", "base_sha": g["sha"]}, {"A"}, None)
    with pytest.raises(relay.RelayError):                                 # not a mapping: refused, file kept
        relay.handle("rules_put", {"company_key": "A", "rules_yaml": "- a\n- b\n", "base_sha": r["sha"]}, {"A"}, None)
    assert cr.read_text("A") == text
    with pytest.raises(relay.RelayError):
        relay.handle("rules_get", {"company_key": "C"}, {"A"}, None)


def test_owner_rule_edits_during_a_run_are_kept(home):
    import yaml
    from flowiq_agent import company_rules as cr
    from flowiq_agent import workspace
    workspace.install()
    sent = "global:\n  materiality_floor: 10000\nuse_cases:\n  UC5:\n    thresholds:\n      early_days: 7\n"
    p = cr.rules_path("A"); p.parent.mkdir(parents=True, exist_ok=True)
    mine = "global:\n  materiality_floor: 50000\nuse_cases:\n  UC5:\n    thresholds: {}\n"   # owner: floor changed, early_days removed
    engine = ("global:\n  materiality_floor: 10000\nuse_cases:\n  UC5:\n    enabled: true\n    thresholds:\n      early_days: 7\n"
              "      penalty_ledgers: [Late Fee]\n")
    p.write_text(engine, encoding="utf-8")                                # what the unpack wrote
    assert cr.merge_after_run("A", sent, mine)
    out = yaml.safe_load(cr.read_text("A"))
    assert out["global"]["materiality_floor"] == 50000                    # owner's value
    assert "early_days" not in out["use_cases"]["UC5"]["thresholds"]      # owner's removal
    assert out["use_cases"]["UC5"]["enabled"] is True                     # engine's selection kept
    assert out["use_cases"]["UC5"]["thresholds"]["penalty_ledgers"] == ["Late Fee"]
    assert not cr.merge_after_run("A", sent, sent)                        # no owner edit: engine file stays


def test_workspace_view_one_trip(tmp_path):
    """The company page reads everything in one relay call: findings carry their review outcome, FlowIQ's suggestion for the
    ones held for the owner, and an owner decision still waiting for the re-check; actions carry their prepared message."""
    from flowiq_agent import relay
    base = tmp_path / "co"
    for d in ("review", "findings", "actions", "state"):
        (base / d).mkdir(parents=True)
    (base / "findings" / "findings_latest.csv").write_text(
        "finding_id,use_case,severity,title,party,amount_at_stake\n"
        "F1,UC4,high,Possible double payment: ASHOK,ASHOK,24797\n"
        "F2,UC1,medium,Overdue: COACH,COACH,1200\n"
        "F3,UC2,low,Credit limit: DILLI,DILLI,0\n", encoding="utf-8")
    (base / "review" / "review_state.json").write_text(json.dumps({"F1": {"decision": "keep", "reason": "confirmed", "by": "FlowIQ"}}))
    (base / "review" / "needs_owner.json").write_text(json.dumps({"items": [
        {"finding_id": "F2", "decision": "drop", "confidence": 0.55, "reason": "a later receipt may cover it"},
        {"finding_id": "F3", "decision": "drop", "confidence": 0.6, "reason": "limit not set"}],
        "rule_suggestions": [{"finding_id": "F2", "suggestion": "Allocate receipts to bills"}]}))
    (base / "review" / "owner_decisions.json").write_text(json.dumps([{"finding_id": "F3", "decision": "keep", "reason": "checked the ledger"}]))
    (base / "actions" / "prepared_actions.json").write_text(json.dumps({"prepared": {"F1": {
        "reason": "two payments", "action": {"type": "vendor_confirmation", "subject": "Please confirm", "body": "Dear ASHOK",
                                              "recipients": [{"name": "ASHOK", "address": "", "kind": "party", "role": "supplier"}]}}}}))
    w = relay.workspace_view("co", base)
    by = {f["finding_id"]: f for f in w["findings"]}
    assert by["F1"]["review"] == "keep"
    assert by["F2"]["review"] == "needs_owner" and by["F2"]["ai_suggestion"] == "drop" and by["F2"]["confidence"] == 0.55
    assert by["F3"]["owner_pending"] == "keep"
    assert w["rule_suggestions"][0]["suggestion"] == "Allocate receipts to bills"
    a = w["actions"][0]
    assert a["finding_id"] == "F1" and a["status"] == "Ready" and a["subject"] == "Please confirm"
    assert a["recipients"][0]["address"] == "" and a["party"] == "ASHOK" and a["use_case"] == "UC4"


def _fu_company(tmp_path):
    base = tmp_path / "co"
    for d in ("review", "findings", "actions", "comms"):
        (base / d).mkdir(parents=True)
    (base / "findings" / "findings_latest.csv").write_text("finding_id,use_case,severity,title,party,amount_at_stake\nF1,UC1,high,Overdue: ACME,ACME,50000\n", encoding="utf-8")
    (base / "actions" / "prepared_actions.json").write_text(json.dumps({"prepared": {"F1": {"action": {
        "type": "reminder", "subject": "Payment reminder", "body": "Dear ACME", "recipients": [{"name": "ACME", "address": "ap@acme.example", "kind": "party"}]}}}}))
    (base / "comms" / "comm_log.json").write_text(json.dumps({"actions": {"F1": {
        "group": "customer_payment", "group_name": "Customer payment reminders", "state": "draft_ready", "state_label": "Reminder 1 ready for your approval",
        "reminders_sent": 0, "max_reminders": 3, "messages_sent": 1, "events": [{"at": "2026-11-10T10:00", "kind": "email", "step": 0}],
        "draft": {"stage": "reminder_1", "step": 1, "kind": "reminder", "tone": "Firm reminder", "due": "2026-11-17",
                  "to": [{"name": "ACME", "address": "ap@acme.example"}], "cc": [{"name": "Finance head", "address": ""}],
                  "subject": "Reminder: Rs 50,000 still outstanding", "body": "Dear ACME, ...", "channel": "email", "missing": ["Finance head"]}}}}))
    return base


def test_followup_approve_and_record(tmp_path):
    """A drafted follow-up is returned for sending exactly as drafted (edits allowed), recorded with what was sent, and the
    same step cannot be sent twice."""
    from flowiq_agent import relay
    base = _fu_company(tmp_path)
    d = relay.approve("co", base, {"finding_id": "F1", "channel": "followup", "body": "Dear ACME, edited"}, None)["deliver"]
    assert d["to"] == ["ap@acme.example"] and d["cc"] == [] and d["step"] == 1 and d["tone"] == "Firm reminder"
    assert d["body"] == "Dear ACME, edited" and d["edited"] is True and "whatsapp" not in d
    relay.mark_sent("co", base, {"finding_id": "F1", "channel": "followup", "ok": True, "by": "Owner", "provider_id": "m1",
                                 "to": d["to"], "cc": d["cc"], "subject": d["subject"], "body": d["body"], "step": 1, "tone": d["tone"]})
    doc = json.loads((base / "actions" / "db_export.json").read_text())["actions"][0]
    f = doc["followups"][0]
    assert f["step"] == 1 and f["status"] == "Sent" and f["approved_by"] == "Owner" and f["at"] and f["body"] == "Dear ACME, edited"
    log = json.loads((base / "comms" / "comm_log.json").read_text())["actions"]["F1"]
    assert log["state"] == "sent" and log["draft"] is None and log["events"][-1]["step"] == 1
    with pytest.raises(relay.RelayError):
        relay.approve("co", base, {"finding_id": "F1", "channel": "followup"}, None)


def test_first_message_records_send_date_and_message(tmp_path):
    """The first message's send date and content are recorded: follow-ups and the closure check count from it."""
    from flowiq_agent import relay
    base = _fu_company(tmp_path)
    relay.mark_sent("co", base, {"finding_id": "F1", "channel": "email", "ok": True, "by": "Owner", "provider_id": "m0",
                                 "to": ["ap@acme.example"], "cc": [], "subject": "Payment reminder", "body": "Dear ACME"})
    doc = json.loads((base / "actions" / "db_export.json").read_text())["actions"][0]
    assert doc["status"] == "Waiting for Tally confirmation" and doc["executed_at"] and doc["sent_to"] == ["ap@acme.example"]
    assert doc["subject"] == "Payment reminder" and doc["body_sent"] == "Dear ACME"


def test_reply_feeds_followups(tmp_path):
    from flowiq_agent import relay
    base = _fu_company(tmp_path)
    relay.add_reply(base, {"finding_id": "F1", "date": "2026-11-20", "type": "promise_to_pay", "summary": "Will pay on 30th",
                           "promised_date": "2026-11-30", "promised_amount": 50000, "from": "ap@acme.example"})
    feed = json.loads((base / "comms" / "replies_feed.json").read_text())["replies"]
    assert feed[0]["type"] == "promise" and feed[0]["promise_date"] == "2026-11-30" and feed[0]["finding_id"] == "F1"


def test_team_roles_saved_per_company(tmp_path):
    from flowiq_agent import relay
    r = relay.team_put("co", {"roles": [{"role": "finance_head", "name": "R. Gupta", "email": "fh@co.example"}]})
    fh = next(x for x in r["roles"] if x["role"] == "finance_head")
    assert fh["email"] == "fh@co.example" and relay.team_get("other")["roles"][0]["email"] == ""
    with pytest.raises(relay.RelayError):
        relay.team_put("co", {"roles": [{"role": "finance_head", "email": "not-an-email"}]})


def test_store_keeps_pc_owned_files():
    """A run's result never replaces the approvals, replies or delivery logs written on this PC."""
    from flowiq_agent import bundle, jobs
    import io, tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in (("companies/co/actions/db_export.json", b"OLD"), ("companies/co/actions/actions.json", b"NEW")):
            ti = tarfile.TarInfo(name); ti.size = len(data); t.addfile(ti, io.BytesIO(data))
    from flowiq_agent import paths
    (paths.WORKSPACE / "companies" / "co" / "actions").mkdir(parents=True, exist_ok=True)
    (paths.WORKSPACE / "companies" / "co" / "actions" / "db_export.json").write_text("APPROVED")
    bundle.unpack(buf.getvalue(), paths.WORKSPACE, jobs.RESULT_PREFIXES("co"), keep=jobs.AGENT_OWNED("co"))
    assert (paths.WORKSPACE / "companies" / "co" / "actions" / "db_export.json").read_text() == "APPROVED"
    assert (paths.WORKSPACE / "companies" / "co" / "actions" / "actions.json").read_text() == "NEW"


def test_pc_works_out_followups_within_seconds(home):
    """A first message recorded in the Action Hub (no full run since) is enough for the follow-up engine on the PC to draft
    the next reminder; a delivery event marks a bounce on it. No use-case logic is installed on the PC for this."""
    import datetime as dt
    from flowiq_agent import local, relay, workspace
    ws = workspace.install()
    names = {p.name for p in (ws / "scripts").glob("*.py")}
    assert "followup_engine.py" in names and "run_usecases.py" not in names and "action_engine.py" not in names
    workspace.write_companies([{"tally_name": "Any Trading Co"}])
    cid = "Any_Trading_Co"
    base = workspace.company_dir(cid)
    for d in ("actions", "comms", "findings", "state"):
        (base / d).mkdir(parents=True, exist_ok=True)
    (base / "findings" / "findings_latest.csv").write_text("finding_id,use_case,severity,title,party,amount_at_stake\nF1,UC1,high,Overdue: ACME,ACME,50000\n")
    (base / "actions" / "prepared_actions.json").write_text(json.dumps({"prepared": {"F1": {"action": {
        "type": "reminder", "party": "ACME", "amount": 50000, "subject": "Payment reminder", "body": "Dear ACME",
        "recipients": [{"name": "ACME", "address": "ap@acme.example", "kind": "party"}]}}}}))
    sent = (dt.datetime.now() - dt.timedelta(days=9)).replace(microsecond=0).isoformat()
    (base / "actions" / "db_export.json").write_text(json.dumps({"actions": [{"finding_id": "F1", "status": "Waiting for Tally confirmation",
        "executed_at": sent, "approved_at": sent, "channel": "email", "sent_to": ["ap@acme.example"], "subject": "Payment reminder"}]}))
    notices = []
    local.set_notifier(lambda c, w: notices.append((c, w)))
    assert local.refresh_now(cid, "sent")
    c = json.loads((base / "comms" / "comm_log.json").read_text())["actions"]["F1"]
    assert c["state"] == "draft_ready" and c["draft"]["stage"] == "reminder_1" and notices == [(cid, "sent")]
    relay.delivery_status(cid, base, {"finding_id": "F1", "step": "0", "status": "Bounced (address does not exist)"})
    assert local.refresh_now(cid, "delivery")
    c = json.loads((base / "comms" / "comm_log.json").read_text())["actions"]["F1"]
    assert c["bounced"].startswith("Bounced") and "not delivered" in c["state_label"]
    assert relay.approve(cid, base, {"finding_id": "F1", "channel": "email"}, None)["deliver"]["to"] == ["ap@acme.example"]   # may be sent again


def test_folder_sources_any_name_fingerprinted_incremental(tmp_path):
    """A folder anywhere, any name: copied under its stable id with size, time, SHA-256 and the original path; a ZIP's files are
    unpacked; nothing is copied twice; an edit and a deletion are detected; the source folder is never changed."""
    import json, os, time, zipfile
    from flowiq_agent import sources
    src = tmp_path / "Some Folder" / "deep"
    src.mkdir(parents=True)
    (src / "a.csv").write_text("Party,Email\nX,x@y.example\n")
    with zipfile.ZipFile(src / "pack.zip", "w") as z:
        z.writestr("inner/b.xml", "<r/>")
        z.writestr("../evil.csv", "x")
    (src / "skip.exe").write_text("no")
    ev = tmp_path / "evidence"
    lst = [{"label": "Whatever", "path": str(src)}]
    assert sources.changed("C1", lst, ev)                          # never copied yet
    assert sources.mirror(lst, ev, "C1") == 2
    sid = sources.source_id("C1", str(src))
    man = json.loads((ev / "_sources" / f"{sid}.manifest.json").read_text())["files"]
    assert set(man) == {"a.csv", "pack.zip"} and len(man["a.csv"]["sha256"]) == 64 and man["a.csv"]["original"].endswith("a.csv")
    assert [m["rel"] for m in man["pack.zip"]["members"]] == ["pack.zip.d/inner/b.xml"]        # no path escape
    assert (ev / "_sources" / sid / "pack.zip.d" / "inner" / "b.xml").exists() and not (ev / "_sources" / "evil.csv").exists()
    reg = json.loads((ev / "_sources" / "sources.json").read_text())["sources"]
    assert reg[0]["id"] == sid and reg[0]["label"] == "Whatever" and reg[0]["path"] == str(src)
    assert not sources.changed("C1", lst, ev) and sources.mirror(lst, ev, "C1") == 0              # nothing twice
    time.sleep(0.01)
    (src / "a.csv").write_text("Party,Email\nX,x@y.example\nZ,z@y.example\n")
    os.utime(src / "a.csv", (time.time() + 5, time.time() + 5))
    (src / "pack.zip").unlink()
    assert sources.changed("C1", lst, ev) == [sid]
    assert sources.mirror(lst, ev, "C1") == 1
    man = json.loads((ev / "_sources" / f"{sid}.manifest.json").read_text())["files"]
    assert set(man) == {"a.csv"} and not (ev / "_sources" / sid / "pack.zip.d").exists()
    assert (src / "skip.exe").exists() and "Z,z@y" in (src / "a.csv").read_text()                  # source untouched
    assert sources.with_ids("C1", lst)[0]["id"] == sid                                              # same id every time


def test_folder_watch_asks_for_a_read_once_files_settle(tmp_path, monkeypatch):
    """A new file is reported only once the folder has stopped changing (or at once after a folder is added in setup), and
    the same state is not reported twice."""
    from flowiq_agent import service, workspace
    src = tmp_path / "Docs"; src.mkdir(); (src / "x.csv").write_text("a,b\n1,2\n")
    monkeypatch.setattr(workspace, "company_dir", lambda cid: tmp_path / "co" / cid)
    a = service.Agent.__new__(service.Agent)
    a._ev_seen, a._ev_sent, a.ev_force = {}, {}, False
    monkeypatch.setattr(service.Agent, "settings", property(lambda self: {"companies": [{"company_key": "C1"}], "sources": {"C1": [{"label": "D", "path": str(src)}]}}))
    calls = []
    client = type("C", (), {"call": lambda self, *a_, **k: calls.append(a_)})()
    a._evidence(client); assert not calls                       # first sight: wait until it stops changing
    a._evidence(client); assert calls == [("POST", "/api/agent/evidence", {"company_key": "C1"})]
    a._evidence(client); assert len(calls) == 1                   # same state: not asked again
    a.ev_force = True; (src / "y.csv").write_text("c\n")
    a._evidence(client); assert len(calls) == 2                   # added in setup: at once


def test_owner_document_decision_kept_on_pc(tmp_path):
    import json
    from flowiq_agent import relay
    base = tmp_path / "co"; (base / "evidence" / "intake").mkdir(parents=True)
    sha = "a" * 64
    (base / "evidence" / "intake" / "files.json").write_text(json.dumps({"files": {sha: {"type": "contacts", "status": "review"}}}))
    (base / "evidence" / "intake" / "review.json").write_text(json.dumps({"types": {"contacts": "Contact list", "gstr2b": "GSTR-2B"}}))
    assert relay.document_decide(base, {"sha": sha, "decision": "confirm"}, "Owner")["type"] == "contacts"
    assert relay.document_decide(base, {"sha": sha, "decision": "type", "type": "gstr2b", "period": "2026-03"}, "Owner")["type"] == "gstr2b"
    o = json.loads((base / "evidence" / "intake" / "overrides.json").read_text())[sha]
    assert o["type"] == "gstr2b" and o["period"] == "2026-03"
    import pytest
    with pytest.raises(relay.RelayError):
        relay.document_decide(base, {"sha": sha, "decision": "type", "type": "made_up"}, "Owner")
    with pytest.raises(relay.RelayError):
        relay.document_decide(base, {"sha": "b" * 64, "decision": "confirm"}, "Owner")
    v = relay.documents_view(base)
    assert v["overrides"][sha]["type"] == "gstr2b"


def test_folder_picker_failure_is_reported_not_hidden():
    import pytest
    from flowiq_agent import setup_ui
    assert '"' not in setup_ui.BROWSE_PS and "MyComputer" in setup_ui.BROWSE_PS          # never rooted at Desktop
    assert setup_ui.parse_browse(0, "PATH:C:\\Data\\Contacts\r\n", "") == {"path": "C:\\Data\\Contacts"}
    assert setup_ui.parse_browse(0, "CANCELLED\n", "") == {"path": "", "cancelled": True}
    with pytest.raises(ValueError, match="could not open.*root folder.*Paste the folder"):
        setup_ui.parse_browse(2, "", 'Exception calling "ShowDialog": "Unable to retrieve the root folder."\n')
    with pytest.raises(ValueError, match="exit code 1"):
        setup_ui.parse_browse(1, "", "")
