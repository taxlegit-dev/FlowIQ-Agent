"""Zoho CRM connector: own Self Client sign-in on this PC, data centres, organisation binding, incremental fetch of deals and
accounts, deleted deals, stage log, unchanged files not rewritten, and the run status. Zoho is simulated (no network)."""
import csv
import io
import json

import pytest

SECRET = "1000.REFRESH-TOKEN-SHOULD-NEVER-LEAK"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWIQ_AGENT_HOME", str(tmp_path / "home"))
    import importlib
    from flowiq_agent import paths, workspace
    importlib.reload(paths)
    importlib.reload(workspace)
    paths.ensure()
    yield tmp_path


class Zoho:
    """A tiny Zoho CRM: token server + CRM API for one India org. Records every call."""
    API = "https://www.zohoapis.in/crm/v8"

    def __init__(self, org="ZG-1"):
        self.calls, self.org = [], org
        self.deals = {str(i): {"id": str(i), "Deal_Name": f"Deal {i}", "Stage": "Qualification", "Amount": 1000 * i, "Probability": 10,
                               "Closing_Date": "2026-12-31", "Owner": {"name": "Asha", "id": "U1", "email": "asha@example.com"},
                               "Account_Name": {"name": "Acme Ltd", "id": "A1"}, "Created_Time": "2026-10-01T10:00:00+05:30",
                               "Modified_Time": "2026-11-01T10:00:00+05:30"} for i in range(1, 251)}
        self.deleted, self.changed = [], set()

    def request(self, method, url, headers=None, body=None, raw=False):
        self.calls.append((method, url, dict(headers or {}), body))
        if url == "https://accounts.zoho.in/oauth/v2/token":
            form = dict(x.split("=", 1) for x in body.split("&"))
            if form.get("code") == "bad" or form.get("refresh_token") == "dead":
                return {"error": "invalid_code"}
            out = {"access_token": "1000.ACCESS", "api_domain": "https://www.zohoapis.in", "expires_in": 3600}
            if form["grant_type"] == "authorization_code":
                out["refresh_token"] = SECRET
            return out
        assert headers.get("Authorization") == "Zoho-oauthtoken 1000.ACCESS"
        path, _, q = url[len(self.API):].partition("?")
        params = dict(x.split("=", 1) for x in q.split("&")) if q else {}
        if path == "/org":
            return {"org": [{"zgid": self.org, "company_name": "Acme Sales Pvt Ltd", "iso_code": "INR", "time_zone": "Asia/Kolkata"}]}
        if path == "/settings/fields":
            if params["module"] == "Deals":
                return {"fields": [{"api_name": f} for f in ("Deal_Name", "Account_Name", "Owner", "Amount", "Probability", "Closing_Date",
                                                            "Created_Time", "Modified_Time")] + [{"api_name": "Stage", "pick_list_values": [
                    {"display_value": "Qualification", "sequence_number": 1, "probability": 10, "forecast_type": "Open"},
                    {"display_value": "Closed Won", "sequence_number": 9, "probability": 100, "forecast_type": "Closed Won"}]}]}
            return {"fields": [{"api_name": "Account_Name"}, {"api_name": "Owner"}, {"api_name": "GSTIN_No", "field_label": "GSTIN"}]}
        if path == "/users":
            return {"users": [{"id": "U1", "full_name": "Asha", "email": "asha@example.com", "status": "active"}], "info": {"more_records": False}}
        if path == "/Deals":
            assert "Pipeline" not in params["fields"]                       # only fields this org has are asked for
            since = headers.get("If-Modified-Since", "")
            rows = [d for i, d in self.deals.items() if not since or i in self.changed]
            start = 0 if not params.get("page_token") else int(params["page_token"])
            page = rows[start:start + 200]
            more = start + 200 < len(rows)
            return {"data": page, "info": {"more_records": more, "next_page_token": str(start + 200) if more else None}} if page else {}
        if path == "/Deals/deleted":
            return {"data": [{"id": i, "deleted_time": "2026-12-14T09:00:00+05:30"} for i in self.deleted], "info": {"more_records": False}}
        if path == "/Accounts":
            assert "GSTIN_No" in params["fields"]
            return {"data": [{"id": "A1", "Account_Name": "Acme Ltd", "GSTIN_No": "09aaaaa4821h1zq", "Owner": {"name": "Asha"}}],
                    "info": {"more_records": False}}
        raise AssertionError(f"unexpected call {method} {url}")


def rows(p):
    return list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"))))


def connect(z):
    from flowiq_agent.connectors import auth
    return auth.connect_own("ACME", "zoho_crm", {"dc": "in", "client_id": "1000.CID", "client_secret": "csecret", "code": "1000.code"}, http=z)


def test_own_self_client_connects_in_its_data_centre_and_binds_the_org():
    from flowiq_agent import paths
    from flowiq_agent.connectors import accounts
    z = Zoho()
    rec = connect(z)
    assert rec["account_label"] == "Zoho CRM: Acme Sales Pvt Ltd" and rec["options"]["org_id"] == "ZG-1"
    assert rec["options"]["api_domain"] == "https://www.zohoapis.in" and rec["mode"] == "own"
    assert z.calls[0][1] == "https://accounts.zoho.in/oauth/v2/token"         # India accounts server, chosen data centre
    assert SECRET not in json.dumps(accounts.summary()) and SECRET.encode() not in paths.SECURE_FILE.read_bytes()
    with pytest.raises(ValueError, match="valid for 10 minutes"):
        from flowiq_agent.connectors import auth
        auth.connect_own("ACME", "zoho_crm", {"dc": "in", "client_id": "c", "client_secret": "s", "code": "bad"}, http=z)
    with pytest.raises(ValueError, match="Choose the Zoho data centre"):
        from flowiq_agent.connectors import auth
        auth.connect_own("ACME", "zoho_crm", {"dc": "xx", "client_id": "c", "client_secret": "s", "code": "c"}, http=z)


def test_first_run_full_then_incremental_with_deletes_and_stage_log():
    import flowiq_agent.connectors as connectors
    from flowiq_agent.connectors import accounts
    from flowiq_agent.connectors.base import root
    z = Zoho()
    connect(z)
    import flowiq_agent.connectors.zoho_crm as zc
    factories = {"zoho_crm": lambda: zc.ZohoCrm(http=z)}
    res = connectors.run_all(None, "ACME", factories=factories, http=z)
    assert res[0]["ok"], res
    out = root("ACME") / "zoho_crm"
    d = rows(out / "deals.csv")
    assert len(d) == 250 and d[0]["owner_email"] == "asha@example.com" and d[0]["account_name"] == "Acme Ltd"   # 2 pages via page token
    assert rows(out / "accounts.csv")[0]["gstin"] == "09AAAAA4821H1ZQ"
    assert [r["forecast_type"] for r in rows(out / "stages.csv")] == ["Open", "Closed Won"]
    hints = json.loads((out / ".flowiq_types.json").read_text())["files"]
    assert {h["type"] for h in hints.values()} == {"crm_records"} and "deals.csv" in hints
    assert accounts.get("ACME", "zoho_crm")["options"]["org_name"] == "Acme Sales Pvt Ltd"
    first_calls = len(z.calls)
    # second run: one deal moved stage, one deleted; only changes are asked for
    z.deals["5"].update(Stage="Closed Won", Modified_Time="2026-12-14T11:00:00+05:30")
    z.changed, z.deleted = {"5"}, ["7"]
    mtime = (out / "accounts.csv").stat().st_mtime_ns
    res = connectors.run_all(None, "ACME", factories=factories, http=z)
    assert res[0]["ok"], res
    deal_calls = [c for c in z.calls[first_calls:] if "/Deals?" in c[1]]
    assert deal_calls and all(c[2].get("If-Modified-Since") for c in deal_calls)
    d = {r["id"]: r for r in rows(out / "deals.csv")}
    assert d["5"]["stage"] == "Closed Won" and "7" not in d and len(d) == 249
    log = {r["deal_id"]: r for r in rows(out / "stage_log.csv")}
    assert log["5"]["stage"] == "Closed Won" and log["5"]["since"].startswith("2026-12-14") and log["1"]["since"].startswith("2026-11-01")
    assert (out / "accounts.csv").stat().st_mtime_ns == mtime                  # unchanged: not rewritten


def test_revoked_sign_in_marks_expired_and_org_change_is_refused():
    import flowiq_agent.connectors as connectors
    import flowiq_agent.connectors.zoho_crm as zc
    from flowiq_agent.connectors import accounts
    z = Zoho()
    connect(z)
    f = {"zoho_crm": lambda: zc.ZohoCrm(http=z)}
    assert connectors.run_all(None, "ACME", factories=f, http=z)[0]["ok"]
    z.org = "ZG-OTHER"
    r = connectors.run_all(None, "ACME", factories=f, http=z)[0]
    assert not r["ok"] and "different Zoho CRM organisation" in r["message"]
    accounts.update("ACME", "zoho_crm", secret={"refresh_token": "dead"})
    r = connectors.run_all(None, "ACME", factories=f, http=z)[0]
    assert not r["ok"] and accounts.get("ACME", "zoho_crm")["status"] == "expired"


def test_api_address_must_be_zoho():
    from flowiq_agent.connectors.base import ConnectorError
    from flowiq_agent.connectors.zoho_crm import api_base
    assert api_base("https://www.zohoapis.in") == "https://www.zohoapis.in/crm/v8"
    assert api_base("https://www.zohoapis.com.au") == "https://www.zohoapis.com.au/crm/v8"
    for bad in ("https://evil.example.com", "http://www.zohoapis.in", "https://www.zohoapis.in.evil.com"):
        with pytest.raises(ConnectorError):
            api_base(bad)
