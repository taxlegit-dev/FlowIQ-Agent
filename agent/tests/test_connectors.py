"""Third-party connectors (Amazon, Flipkart, GST Portal), run and managed on the client's PC: fetched files, their evidence
labels, state between runs, sign-ins kept encrypted here (own app keys or "Sign in with FlowIQ"), a failing or expired connection
never failing the run, and the labels reaching the engine's manifest through sources.mirror. No network: the platforms and the
FlowIQ server are simulated."""
import gzip
import json
from datetime import date
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWIQ_AGENT_HOME", str(tmp_path / "home"))
    import importlib
    from flowiq_agent import paths, workspace
    importlib.reload(paths)
    importlib.reload(workspace)
    paths.ensure()
    yield tmp_path


class FakeHttp:
    """Answers by (method, url prefix) in order of registration; records every call."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def request(self, method, url, headers=None, body=None, raw=False):
        self.calls.append((method, url, headers or {}, body))
        for (m, prefix), fn in self.routes:
            if m == method and url.startswith(prefix):
                return fn(url, body)
        raise AssertionError(f"unexpected call {method} {url}")


def ctx_for(provider, conn_extra=None, today=date(2026, 11, 20)):
    from flowiq_agent.connectors.base import Ctx, root
    conn = {"provider": provider, "access_token": "tok", "options": {}, **(conn_extra or {})}
    return Ctx(cid="ACME", conn=conn, out=root("ACME") / provider, today=today, deadline=0)


def test_amazon_reports_named_like_seller_central():
    from flowiq_agent.connectors.amazon import Amazon, HOSTS
    H = HOSTS["eu"]; made = {}
    def create(url, body):
        rid = str(1000 + len(made)); made[rid] = body; return {"reportId": rid}
    routes = [
        (("GET", f"{H}/reports/2021-06-30/reports?"), lambda u, b: {"reports": [{"reportId": "55500011122", "reportDocumentId": "DS1", "createdTime": "2026-11-10T00:00:00Z", "dataEndTime": "2026-11-09T00:00:00Z"}]}),
        (("POST", f"{H}/reports/2021-06-30/reports"), create),
        (("GET", f"{H}/reports/2021-06-30/reports/"), lambda u, b: {"processingStatus": "DONE", "reportDocumentId": "D" + u.rsplit("/", 1)[1]}),
        (("GET", f"{H}/reports/2021-06-30/documents/DS1"), lambda u, b: {"url": "https://s3.example/stl"}),
        (("GET", f"{H}/reports/2021-06-30/documents/"), lambda u, b: {"url": "https://s3.example/" + u.rsplit("/", 1)[1], "compressionAlgorithm": "GZIP"}),
        (("GET", "https://s3.example/stl"), lambda u, b: b"settlement-id\tamount\n55500011122\t100\n"),
        (("GET", "https://s3.example/"), lambda u, b: gzip.compress(b"col\n1\n")),
    ]
    http = FakeHttp(routes); ctx = ctx_for("amazon")
    Amazon(http=http, poll_s=0).fetch(ctx)
    files = set(ctx.written)
    assert "55500011122.txt" in files                                     # settlement: the id as file name (UC9 reads ^\d{8,}\.txt)
    assert {"All_Orders_202611.txt", "MTR_B2C_202610.csv", "FBA_Customer_Returns_202611.txt", "Inventory_Ledger_Detailed_202610.txt"} <= files
    assert any(f.startswith("Active_Listings_") for f in files)
    assert (ctx.out / "All_Orders_202611.txt").read_bytes() == b"col\n1\n"  # GZIP documents unpacked
    hints = json.loads((ctx.out / ".flowiq_types.json").read_text())["files"]
    assert hints["55500011122.txt"]["type"] == "marketplace_reports" and hints["All_Orders_202611.txt"]["period"] == "2026-11"
    assert all(c[2].get("x-amz-access-token") == "tok" for c in http.calls if c[1].startswith(H))
    assert not any("s3.example" in c[1] and c[2].get("x-amz-access-token") for c in http.calls)   # the token never goes to the file host
    assert all(b["marketplaceIds"] == ["A21TJRUUN4KGV"] for b in made.values())
    assert ctx.state["settlements"] == ["55500011122"] and not ctx.state["pending"]


def test_amazon_report_not_ready_is_collected_next_run():
    from flowiq_agent.connectors.amazon import Amazon, HOSTS
    H = HOSTS["eu"]
    routes = [(("GET", f"{H}/reports/2021-06-30/reports?"), lambda u, b: {"reports": []}),
              (("POST", f"{H}/reports/2021-06-30/reports"), lambda u, b: {"reportId": "9"}),
              (("GET", f"{H}/reports/2021-06-30/reports/9"), lambda u, b: {"processingStatus": "IN_PROGRESS"})]
    ctx = ctx_for("amazon")
    Amazon(http=FakeHttp(routes), poll_s=0, max_wait_s=0).fetch(ctx)            # Amazon still building them: nothing waits
    assert ctx.state["pending"] and not ctx.written


def test_flipkart_orders_returns_paged_and_priced():
    from flowiq_agent.connectors.flipkart import Flipkart, BASE
    page2 = {"hasMore": False, "shipments": [{"dispatchedDate": "2026-11-03T10:00:00", "orderItems": [
        {"orderItemId": "OI2", "orderId": "O2", "orderDate": "2026-11-02T09:00:00", "status": "DELIVERED", "sku": "B", "quantity": 1, "priceComponents": {"totalPrice": 500}}]}]}
    def ship(url, body):
        if url.endswith("/filter/") and body["filter"]["type"] == "postDispatch":
            return {"hasMore": True, "nextPageUrl": "/v3/shipments/filter/?page=2", "shipments": [{"dispatchedDate": "2026-11-02T10:00:00", "orderItems": [
                {"orderItemId": "OI1", "orderId": "O1", "orderDate": "2026-11-01T09:00:00", "status": "SHIPPED", "sku": "A", "quantity": 2, "priceComponents": {"totalPrice": 1200, "sellingPrice": 1100}}]}]}
        return {"hasMore": False, "shipments": []}
    rets = lambda u, b: {"hasMore": False, "returnItems": [{"returnId": "R1", "orderItemId": "OI1", "quantity": 1, "status": "completed", "createdDate": "2026-11-10"}]} if "customer_return" in u and "2026-11" in u else {"hasMore": False, "returnItems": []}
    routes = [(("POST", f"{BASE}/v3/shipments/filter/"), ship), (("GET", f"{BASE}/v3/shipments/filter/?page=2"), lambda u, b: page2),
              (("GET", f"{BASE}/v2/returns"), rets)]
    http = FakeHttp(routes); ctx = ctx_for("flipkart")
    Flipkart(http=http).fetch(ctx)
    import csv
    o = list(csv.DictReader(open(ctx.out / "Flipkart_Orders_202611.csv")))
    assert [r["order_item_id"] for r in o] == ["OI1", "OI2"] and o[0]["invoice_amount"] == "1200.0"
    r = list(csv.DictReader(open(ctx.out / "Flipkart_Returns_202611.csv")))
    assert r == [dict(r[0], return_id="R1", amount="600.0")]              # 1 of 2 units at the order's unit price
    assert all(c[2]["Authorization"] == "Bearer tok" for c in http.calls)
    assert json.loads((ctx.out / ".flowiq_types.json").read_text())["files"]["Flipkart_Orders_202611.csv"]["type"] == "flipkart_reports"
    assert any("payments report" in n for n in ctx.notes)


class FakeApi:
    """The FlowIQ server: answers by path; records (path, body)."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def call(self, method, path, body=None, retries=3, timeout=None):
        self.calls.append((path, body))
        for prefix, fn in self.routes.items():
            if path.startswith(prefix):
                return fn(body)
        raise AssertionError(f"unexpected FlowIQ call {path}")


def test_gst_returns_and_summaries():
    from flowiq_agent.connectors.gst import GstPortal
    b2b = {"data": {"rtnprd": "102026", "docdata": {"b2b": []}}}
    g3 = {"sup_details": {"osup_det": {"txval": 1000, "iamt": 180}, "osup_nil_exmp": {"txval": 9000}, "isup_rev": {"camt": 9, "samt": 9}},
          "itc_elg": {"itc_avl": [{"ty": "OTH", "camt": 50, "samt": 50}], "itc_rev": [{"ty": "RUL", "camt": 10, "samt": 10}], "itc_net": {"camt": 40, "samt": 40}}}
    g1 = {"sec_sum": [{"sec_nm": "B2B", "ttl_tax": 1000, "ttl_igst": 180}]}
    data = {("gstr2b", "102026"): b2b, ("gstr3b", "102026"): g3, ("gstr1", "102026"): g1}
    asked = []
    def fetch_return(kind, period):
        asked.append(period); return data.get((kind, period))
    ctx = ctx_for("gst_portal", {"options": {"gstin": "09AAAAA0000A1Z5"}, "fetch_return": fetch_return})
    GstPortal().fetch(ctx)
    assert "GSTR2B_09AAAAA0000A1Z5_102026.json" in ctx.written
    hints = json.loads((ctx.out / ".flowiq_types.json").read_text())["files"]
    assert hints["GSTR2B_09AAAAA0000A1Z5_102026.json"] == dict(hints["GSTR2B_09AAAAA0000A1Z5_102026.json"], type="gstr2b", period="2026-10")
    import csv
    row = [r for r in csv.DictReader(open(ctx.out / "GSTR3B_Summary.csv")) if r["month"] == "2026-10"][0]
    assert float(row["3_1_c_nil_exempt_outward"]) == 9000 and float(row["4_a_5_itc_all_other"]) == 100 and float(row["4_b_itc_reversed"]) == 20 and float(row["itc"]) == 80
    assert float([r for r in csv.DictReader(open(ctx.out / "GSTR1_Summary.csv")) if r["month"] == "2026-10"][0]["tax_amount"]) == 180
    assert not list(ctx.out.glob("GSTR3B_*.json"))                       # the portal's raw JSON is kept aside, not given to the engine
    assert "112026" not in asked                                          # the month still open is not asked for


def test_failing_connector_never_fails_the_run_and_state_is_recorded():
    from flowiq_agent import connectors, workspace
    from flowiq_agent.connectors import accounts
    from flowiq_agent.connectors.base import Connector, ConnectorError, write

    class Good(Connector):
        ID, LABEL = "amazon", "Amazon (connected)"
        def fetch(self, ctx): write(ctx, "1234567890.txt", b"x", "marketplace_reports")

    class Bad(Connector):
        ID, LABEL = "flipkart", "Flipkart (connected)"
        def fetch(self, ctx): raise ConnectorError("the platform answered 500")

    import flowiq_agent.connectors.auth as auth
    auth_for_run = auth.for_run
    auth.for_run = lambda cid, pid, rec, api=None, http=None: {"provider": pid, "access_token": "t", "options": {}}
    try:
        accounts.connect("ACME", "amazon", "own", {"client_id": "x"}, "Own app")
        accounts.connect("ACME", "flipkart", "own", {"app_id": "y"}, "Self Access app")
        res = connectors.run_all(None, "ACME", factories={"amazon": Good, "flipkart": Bad})
    finally:
        auth.for_run = auth_for_run
    by = {r["provider"]: r for r in res}
    assert by["amazon"]["ok"] and by["amazon"]["files"] == 1 and not by["flipkart"]["ok"] and "500" in by["flipkart"]["message"]
    st = json.loads((workspace.company_dir("ACME") / "state" / "connections.json").read_text())["connectors"]
    assert st["amazon"]["status"] == "connected" and st["flipkart"]["status"] == "error"
    assert accounts.get("ACME", "amazon")["last_fetch_at"] and accounts.get("ACME", "flipkart")["last_error"]
    src = connectors.folder_sources("ACME")
    assert [s["connector"] for s in src] == ["amazon"]                    # only accounts that have fetched something


def test_mirror_carries_connector_labels_to_the_manifest(tmp_path):
    from flowiq_agent import connectors, sources, workspace
    from flowiq_agent.connectors import accounts
    from flowiq_agent.connectors.base import Ctx, root, write
    accounts.connect("ACME", "amazon", "own", {"client_id": "x"}, "Own app")
    ctx = Ctx(cid="ACME", conn={"provider": "amazon"}, out=root("ACME") / "amazon")
    write(ctx, "All_Orders_202611.txt", b"a\n1\n", "marketplace_reports", "2026-11")
    ev = workspace.company_dir("ACME") / "evidence"
    src = connectors.folder_sources("ACME")
    assert sources.mirror(src, ev, "ACME") == 1
    man = json.loads((ev / "_sources" / "cx-amazon.manifest.json").read_text())["files"]
    assert set(man) == {"All_Orders_202611.txt"}                          # the label file itself is not copied
    assert man["All_Orders_202611.txt"]["hint_type"] == "marketplace_reports" and man["All_Orders_202611.txt"]["hint_period"] == "2026-11"
    reg = json.loads((ev / "_sources" / "sources.json").read_text())["sources"]
    assert reg[0]["connector"] == "amazon" and reg[0]["label"] == "Amazon (connected)"
    accounts.remove("ACME", "amazon")
    assert connectors.folder_sources("ACME") == []                        # disconnected: its folder is no longer read


# -- sign-ins kept on this PC ---------------------------------------------------------------------------------------------
SECRET = "Atzr|SECRET-REFRESH-TOKEN-123"


def test_signin_is_encrypted_on_this_pc_and_never_shown_or_reported():
    from flowiq_agent import paths
    from flowiq_agent.connectors import accounts
    accounts.connect("ACME", "amazon", "own", {"client_id": "amzn1.application-oa2-client.abc", "client_secret": "S3", "refresh_token": SECRET},
                     "Own app abc", {"region": "eu"})
    assert SECRET.encode() not in paths.SECURE_FILE.read_bytes()          # AES-GCM, key protected by DPAPI on Windows
    assert accounts.get("ACME", "amazon")["secret"]["refresh_token"] == SECRET
    dump = json.dumps(accounts.summary())
    assert SECRET not in dump and "S3" not in dump and "client_secret" not in dump
    assert accounts.summary()[0]["account_label"] == "Own app abc" and accounts.summary()[0]["mode"] == "own"


def test_amazon_own_app_checked_then_token_each_run():
    from flowiq_agent.connectors import accounts, auth
    from flowiq_agent.connectors.base import ConnectorError
    def lwa(url, body):
        form = dict(x.split("=", 1) for x in body.split("&"))
        if form["refresh_token"].startswith("bad"):
            raise ConnectorError("the platform answered 400", 400)
        assert form["grant_type"] == "refresh_token" and form["client_secret"] == "S3"
        return {"access_token": "Atza|fresh", "expires_in": 3600}
    http = FakeHttp([(("POST", auth.LWA_TOKEN), lwa)])
    rec = auth.connect_own("ACME", "amazon", {"client_id": "cid-123456", "client_secret": "S3", "refresh_token": "Atzr|ok"}, http=http)
    assert rec["status"] == "connected" and rec["options"]["marketplace_id"] == "A21TJRUUN4KGV" and "secret" not in rec
    conn = auth.for_run("ACME", "amazon", accounts.get("ACME", "amazon"), None, http)
    assert conn["access_token"] == "Atza|fresh"
    assert not any("flowiq" in c[1] for c in http.calls)                 # own app: FlowIQ's server is not involved
    with pytest.raises(Exception, match="did not accept"):
        auth.connect_own("ACME", "amazon", {"client_id": "c", "client_secret": "S3", "refresh_token": "bad"}, http=http)
    with pytest.raises(ValueError, match="Enter the"):
        auth.connect_own("ACME", "amazon", {"client_id": "c"}, http=http)


def test_flipkart_self_access_uses_client_credentials():
    from flowiq_agent.connectors import accounts, auth
    import base64
    http = FakeHttp([(("GET", f"{auth.FLIPKART_API}/oauth-service/oauth/token?grant_type=client_credentials&scope=Seller_Api"),
                      lambda u, b: {"access_token": "fk-tok", "expires_in": 3600})])
    auth.connect_own("ACME", "flipkart", {"app_id": "APP-1", "app_secret": "SEC"}, http=http)
    conn = auth.for_run("ACME", "flipkart", accounts.get("ACME", "flipkart"), None, http)
    assert conn["access_token"] == "fk-tok"
    assert http.calls[0][2]["Authorization"] == "Basic " + base64.b64encode(b"APP-1:SEC").decode()


def test_sign_in_with_flowiq_kept_here_and_renewed_through_flowiq():
    from flowiq_agent.api import ApiError
    from flowiq_agent.connectors import accounts, auth
    import flowiq_agent.connectors as connectors
    state = {"n": 0}
    def pickup(b):
        state["n"] += 1
        return {"status": "waiting"} if state["n"] == 1 else {"status": "ready", "secret": '{"refresh_token":"fr1"}', "account_label": "Flipkart seller account", "options": {}}
    def token(b):
        if b["secret"] == "dead":
            raise ApiError(401, "Flipkart no longer accepts this sign-in")
        return {"access_token": "fa", "expires_in": 3600, "secret": '{"refresh_token":"fr2"}'}
    api = FakeApi({"/api/agent/connectors/oauth/flipkart/start": lambda b: {"authorize_url": "https://api.flipkart.net/oauth-service/oauth/authorize?x", "state": "ST", "expires_in": 900},
                   "/api/agent/connectors/oauth/flipkart/pickup": pickup, "/api/agent/connectors/oauth/flipkart/token": token})
    r = auth.flowiq_start(api, "ACME", "flipkart")
    assert r["state"] == "ST" and api.calls[0][1] == {"company_key": "ACME"}
    assert auth.flowiq_pickup(api, "ACME", "flipkart", "ST") is None      # still on Flipkart's page
    rec = auth.flowiq_pickup(api, "ACME", "flipkart", "ST")
    assert rec["mode"] == "flowiq" and accounts.get("ACME", "flipkart")["secret"]["grant"] == '{"refresh_token":"fr1"}'
    conn = auth.for_run("ACME", "flipkart", accounts.get("ACME", "flipkart"), api)
    assert conn["access_token"] == "fa"
    assert accounts.get("ACME", "flipkart")["secret"]["grant"] == '{"refresh_token":"fr2"}'   # rotated sign-in kept on this PC
    accounts.update("ACME", "flipkart", secret={"grant": "dead"})
    from flowiq_agent.connectors.flipkart import Flipkart
    res = connectors.run_all(api, "ACME", factories={"flipkart": Flipkart})
    assert not res[0]["ok"] and accounts.get("ACME", "flipkart")["status"] == "expired"
    with pytest.raises(ValueError, match="connected to FlowIQ"):
        auth.flowiq_start(None, "ACME", "amazon")


def test_gst_own_gsp_otp_session_and_returns_direct():
    from flowiq_agent.connectors import accounts, auth
    base = "https://gsp.example.com/api"
    routes = [(("POST", f"{base}/taxpayer/otp"), lambda u, b: {"txn": "T1"}),
              (("POST", f"{base}/taxpayer/session"), lambda u, b: {"auth_token": "SESS", "expiry": 21600} if b["otp"] == "123456" else (_ for _ in ()).throw(AssertionError())),
              (("GET", f"{base}/returns/gstr2b?gstin=09AAAAA4821H1ZQ&period=102026"), lambda u, b: {"data": {"rtnprd": "102026"}})]
    http = FakeHttp(routes)
    own = {"gsp_base_url": base, "client_id": "gid", "client_secret": "gsec"}
    pend = auth.gst_request_otp(None, "ACME", "own", "09aaaaa4821h1zq", "acme_user", own, http=http)
    assert pend["ref"] == "T1" and pend["gstin"] == "09AAAAA4821H1ZQ"
    rec = auth.gst_verify(None, pend, "123456", http=http)
    assert rec["account_label"] == "GSTIN 09AAAAA4821H1ZQ" and rec["options"]["session_expires_at"]
    s = accounts.get("ACME", "gst_portal")["secret"]
    assert s["session"] == "SESS" and s["client_secret"] == "gsec"
    with pytest.raises(ValueError, match="GSTIN"):
        auth.gst_request_otp(None, "ACME", "own", "123", "acme_user", own, http=http)
    accounts.update("ACME", "gst_portal", secret={"expires_at": "2020-01-01T00:00:00+00:00"})
    from flowiq_agent.connectors.base import SignInExpired
    with pytest.raises(SignInExpired):
        auth.for_run("ACME", "gst_portal", accounts.get("ACME", "gst_portal"))


def test_gst_through_flowiq_sends_the_session_kept_here():
    from flowiq_agent.connectors import accounts, auth
    api = FakeApi({"/api/agent/connectors/gst/otp": lambda b: {"ref": "R"},
                   "/api/agent/connectors/gst/session": lambda b: {"secret": "GRANT", "options": {"gstin": b["gstin"], "session_expires_at": "2099-01-01T00:00:00Z"}},
                   "/api/agent/connectors/gst/return": lambda b: {"data": {"rtnprd": b["period"]}} if b["secret"] == "GRANT" else {}})
    pend = auth.gst_request_otp(api, "ACME", "flowiq", "09AAAAA4821H1ZQ", "acme_user")
    auth.gst_verify(api, pend, "654321")
    assert accounts.get("ACME", "gst_portal")["secret"]["grant"] == "GRANT"
    conn = auth.for_run("ACME", "gst_portal", accounts.get("ACME", "gst_portal"), api)
    assert conn["fetch_return"]("gstr2b", "102026") == {"rtnprd": "102026"}
    assert api.calls[-1] == ("/api/agent/connectors/gst/return", {"secret": "GRANT", "return": "gstr2b", "period": "102026"})


def test_setup_page_state_and_status_report_carry_no_signin():
    from flowiq_agent import secure_store, setup_ui
    from flowiq_agent.connectors import accounts
    import flowiq_agent.connectors as connectors
    secure_store.update(companies=[{"tally_name": "Acme Ltd", "company_key": "ACME"}])
    accounts.connect("ACME", "amazon", "flowiq", {"grant": SECRET}, "Seller A1")

    class Agent:
        last_probe, fetching = {}, {}
        def client(self): return None
    st = setup_ui.Setup(Agent()).state({})
    assert SECRET not in json.dumps(st)
    cx = st["connectors"]
    assert cx["companies"]["ACME"]["accounts"]["amazon"]["account_label"] == "Seller A1" and set(cx["catalog"]) == {"amazon", "flipkart", "gst_portal", "zoho_crm"}
    api = FakeApi({"/api/agent/connectors/status": lambda b: {"ok": True}})
    connectors.report(api, {"ACME", "OTHER"})
    sent = {b["company_key"]: b["connections"] for _, b in api.calls}
    assert SECRET not in json.dumps(sent) and sent["OTHER"] == [] and sent["ACME"][0]["provider"] == "amazon"
