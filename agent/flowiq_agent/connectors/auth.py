"""Sign-ins, all on THIS PC: connecting an account (own app keys, "Sign in with FlowIQ", or the GST Portal's OTP) and turning a
stored sign-in into what one run needs (Ctx.conn).

Own app / own GSP account: the agent talks to Amazon, Flipkart or the GSP directly - FlowIQ's server is not involved.
Sign in with FlowIQ: FlowIQ's registered app keys stay on FlowIQ's server, so the server does only what needs them - it swaps
the platform's one-time code for the sign-in (handed to this agent once, then forgotten), renews an access token from the sign-in
the agent sends, and signs GSP calls. It stores no sign-in and no data.
"""
from __future__ import annotations

import base64
import re
import urllib.parse

from . import accounts
from .base import ConnectorError, Http, SignInExpired
from .catalog import CATALOG, GSTIN_RE
from .gsp import GspFlowIQ, GspOwn, expired

LWA_TOKEN = "https://api.amazon.com/auth/o2/token"
FLIPKART_API = "https://api.flipkart.net"
MARKETPLACE_IN = "A21TJRUUN4KGV"
REFUSED = (400, 401, 403)


def _fields(pid: str, given: dict) -> dict:
    spec = (CATALOG.get(pid) or {}).get("own")
    if not spec:
        raise ValueError("unknown connector")
    out = {}
    for f in spec["fields"]:
        v = str((given or {}).get(f["key"], "")).strip()
        if not v:
            raise ValueError(f"Enter the {f['label']}.")
        if len(v) > 4000:
            raise ValueError(f"The {f['label']} is too long.")
        if f.get("options") and v not in {o[0] for o in f["options"]}:
            raise ValueError(f"Choose the {f['label']}.")
        out[f["key"]] = v
    return out


# -- own apps --------------------------------------------------------------------------------------------------------
def amazon_own_token(s: dict, http: Http) -> str:
    form = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": s["refresh_token"], "client_id": s["client_id"],
                                   "client_secret": s["client_secret"]})
    try:
        r = http.request("POST", LWA_TOKEN, {"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"}, form)
    except ConnectorError as e:
        if e.status in REFUSED:
            raise SignInExpired("Amazon did not accept the app's keys or refresh token - check them, or authorise the app again", e.status) from None
        raise
    if not r.get("access_token"):
        raise SignInExpired("Amazon did not grant access")
    return str(r["access_token"])


def flipkart_own_token(s: dict, http: Http) -> str:
    basic = base64.b64encode(f"{s['app_id']}:{s['app_secret']}".encode()).decode()
    try:
        r = http.request("GET", f"{FLIPKART_API}/oauth-service/oauth/token?grant_type=client_credentials&scope=Seller_Api",
                         {"Authorization": f"Basic {basic}", "Accept": "application/json"})
    except ConnectorError as e:
        if e.status in REFUSED:
            raise SignInExpired("Flipkart did not accept the application id and secret", e.status) from None
        raise
    if not r.get("access_token"):
        raise SignInExpired("Flipkart did not grant access")
    return str(r["access_token"])


def connect_own(cid: str, pid: str, given: dict, http: Http | None = None) -> dict:
    """Amazon / Flipkart / Zoho CRM with the company's own keys: checked against the platform now, then kept (encrypted) on this PC."""
    http = http or Http(retries=1)
    if pid == "zoho_crm":
        return connect_zoho_own(cid, given, http)
    s = _fields(pid, given)
    if pid == "amazon":
        amazon_own_token(s, http)
        return accounts.connect(cid, pid, "own", s, f"Own app {s['client_id'][-6:]}", {"region": "eu", "marketplace_id": MARKETPLACE_IN})
    if pid == "flipkart":
        flipkart_own_token(s, http)
        return accounts.connect(cid, pid, "own", s, f"Self Access app {s['app_id'][-6:]}", {})
    raise ValueError("The GST Portal is connected with its OTP.")


# -- Zoho CRM (own Self Client) ----------------------------------------------------------------------------------------
ZOHO_ACCOUNTS = {"in": "https://accounts.zoho.in", "com": "https://accounts.zoho.com", "eu": "https://accounts.zoho.eu",
                 "com.au": "https://accounts.zoho.com.au", "jp": "https://accounts.zoho.jp", "ca": "https://accounts.zohocloud.ca",
                 "sa": "https://accounts.zoho.sa", "uk": "https://accounts.zoho.uk"}
FORM = {"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8", "Accept": "application/json"}


def _zoho_token(http: Http, accounts: str, form: dict) -> dict:
    if accounts not in ZOHO_ACCOUNTS.values():
        raise SignInExpired("the Zoho sign-in names an unknown Zoho address - connect Zoho CRM again")
    try:
        r = http.request("POST", f"{accounts}/oauth/v2/token", FORM, urllib.parse.urlencode(form))
    except ConnectorError as e:
        if e.status in REFUSED:
            raise SignInExpired("Zoho did not accept the sign-in - connect Zoho CRM again", e.status) from None
        raise
    if r.get("error") or not r.get("access_token"):           # Zoho answers 200 with {"error": "invalid_code" | "invalid_client" ...}
        err = str(r.get("error") or "no access token")
        msg = {"invalid_code": "Zoho did not accept the code or the sign-in (a generated code is valid for 10 minutes and works once)",
               "invalid_client": "Zoho did not accept the client ID or secret",
               "invalid_client_secret": "Zoho did not accept the client secret"}.get(err, f"Zoho refused the sign-in ({err[:40]})")
        raise SignInExpired(msg)
    return r


def zoho_org(http: Http, api_domain: str, token: str) -> dict:
    from .zoho_crm import api_base
    r = http.request("GET", f"{api_base(api_domain)}/org", {"Authorization": f"Zoho-oauthtoken {token}", "Accept": "application/json"})
    org = (r.get("org") or [{}])[0] if isinstance(r, dict) else {}
    if not org:
        raise ConnectorError("Zoho CRM did not return the organisation - check that the sign-in has the ZohoCRM.org.READ scope")
    return org


def connect_zoho_own(cid: str, given: dict, http: Http | None = None) -> dict:
    """Zoho CRM with the company's own Self Client: the generated code is swapped for a refresh token here, on this PC."""
    http = http or Http(retries=1)
    s = _fields("zoho_crm", given)
    acc = ZOHO_ACCOUNTS[s["dc"]]
    try:
        r = _zoho_token(http, acc, {"grant_type": "authorization_code", "client_id": s["client_id"], "client_secret": s["client_secret"], "code": s["code"]})
    except SignInExpired as e:
        raise ValueError(str(e) + ".") from None
    if not r.get("refresh_token"):
        raise ValueError("Zoho gave no refresh token: generate a new code in the Self Client and try again.")
    org = zoho_org(http, r.get("api_domain", ""), r["access_token"])
    return accounts.connect(cid, "zoho_crm", "own",
                            {"client_id": s["client_id"], "client_secret": s["client_secret"], "refresh_token": r["refresh_token"], "accounts_server": acc},
                            f"Zoho CRM: {org.get('company_name') or 'organisation'}",
                            {"dc": s["dc"], "api_domain": r.get("api_domain", ""), "org_id": str(org.get("zgid") or org.get("id") or ""),
                             "org_name": org.get("company_name", "")})


# -- Sign in with FlowIQ (Amazon, Flipkart, Zoho CRM) --------------------------------------------------------------------------------
def _api_error(e, what: str) -> ConnectorError:
    msg = str(e).split(": ", 1)[-1][:200]
    if getattr(e, "status", 0) in (400, 401, 403, 410, 412):
        return SignInExpired(f"{what} no longer accepts this sign-in - sign in again in FlowIQ Agent > Connections", e.status)
    return ConnectorError(msg or f"FlowIQ could not reach {what}", getattr(e, "status", 0))


def flowiq_start(api, cid: str, pid: str) -> dict:
    """The platform's consent page for FlowIQ's app (opened in the browser on this PC) and the one-time state to collect it."""
    if api is None:
        raise ValueError("Sign in with FlowIQ needs this computer connected to FlowIQ (step 1). Or use your own app.")
    if (CATALOG.get(pid) or {}).get("kind") != "oauth":
        raise ValueError("unknown sign-in")
    from ..api import ApiError
    try:
        return api.call("POST", f"/api/agent/connectors/oauth/{pid}/start", {"company_key": cid}, retries=1)
    except ApiError as e:
        raise ValueError(str(e).split(": ", 1)[-1][:200]) from None


def flowiq_pickup(api, cid: str, pid: str, state: str) -> dict | None:
    """Collect a finished sign-in (once; FlowIQ forgets it as it hands it over). None while the owner is still on the platform."""
    r = api.call("POST", f"/api/agent/connectors/oauth/{pid}/pickup", {"state": state}, retries=1)
    if r.get("status") == "ready":
        return accounts.connect(cid, pid, "flowiq", {"grant": str(r["secret"])}, str(r.get("account_label", "")), r.get("options") or {})
    if r.get("status") == "failed":
        raise ValueError(str(r.get("error") or "The sign-in was not completed"))
    return None


def flowiq_token(api, pid: str, grant: str) -> tuple[str, str | None]:
    if api is None:
        raise ConnectorError("this computer is not connected to FlowIQ, which renews this sign-in")
    from ..api import ApiError
    try:
        r = api.call("POST", f"/api/agent/connectors/oauth/{pid}/token", {"secret": grant}, retries=2)
    except ApiError as e:
        raise _api_error(e, CATALOG[pid]["short"]) from None
    if not r.get("access_token"):
        raise SignInExpired(f"{CATALOG[pid]['short']} did not renew the access")
    return str(r["access_token"]), (str(r["secret"]) if r.get("secret") else None)


# -- GST Portal (OTP) ------------------------------------------------------------------------------------------------------
def gst_request_otp(api, cid: str, mode: str, gstin: str, username: str, given: dict | None = None, http: Http | None = None) -> dict:
    """Step 1: the portal sends an OTP to the taxpayer. Returns what step 2 needs (kept in memory by the setup page only)."""
    g = (gstin or "").strip().upper()
    if not re.match(GSTIN_RE, g):
        raise ValueError("Enter the 15-character GSTIN.")
    user = (username or "").strip()
    if not 3 <= len(user) <= 60:
        raise ValueError("Enter the GST Portal user name.")
    if mode == "own":
        own = _fields("gst_portal", given or {})
        client = GspOwn(own["gsp_base_url"], own["client_id"], own["client_secret"], http=http)
    elif mode == "flowiq":
        own, client = {}, GspFlowIQ(api)
    else:
        raise ValueError("Choose how to connect.")
    ref = client.request_otp(g, user)
    return {"cid": cid, "mode": mode, "gstin": g, "username": user, "ref": ref, "own": own}


def gst_verify(api, pending: dict, otp: str, http: Http | None = None) -> dict:
    code = (otp or "").strip()
    if not re.fullmatch(r"\d{4,8}", code):
        raise ValueError("Enter the OTP the GST Portal sent.")
    g, user, mode = pending["gstin"], pending["username"], pending["mode"]
    if mode == "own":
        o = pending["own"]
        session, exp = GspOwn(o["gsp_base_url"], o["client_id"], o["client_secret"], http=http).open_session(g, user, code, pending["ref"])
        secret = {**o, "session": session, "expires_at": exp}
    else:
        grant, exp = GspFlowIQ(api).open_session(g, user, code, pending["ref"])
        secret = {"grant": grant, "expires_at": exp}
    secret.update(gstin=g, username=user)
    return accounts.connect(pending["cid"], "gst_portal", mode, secret, f"GSTIN {g}", {"gstin": g, "session_expires_at": exp})


# -- one run ---------------------------------------------------------------------------------------------------------------
def for_run(cid: str, pid: str, rec: dict, api=None, http: Http | None = None) -> dict:
    """Ctx.conn for one run. Raises SignInExpired when the stored sign-in is no longer accepted (marked expired by the caller)."""
    http = http or Http()
    s, mode, opts = rec.get("secret") or {}, rec.get("mode"), dict(rec.get("options") or {})
    conn = {"provider": pid, "mode": mode, "options": opts}
    if pid == "gst_portal":
        if s.get("expires_at") and expired(s["expires_at"]):
            raise SignInExpired("the GST Portal session has ended - verify a new OTP in FlowIQ Agent > Connections")
        if mode == "own":
            c = GspOwn(s["gsp_base_url"], s["client_id"], s["client_secret"], http=Http(timeout=90, retries=2))
            conn["fetch_return"] = lambda kind, period: c.fetch_return(s["session"], s["gstin"], s["username"], kind, period)
        else:
            c2 = GspFlowIQ(api)
            conn["fetch_return"] = lambda kind, period: c2.fetch_return(s["grant"], kind, period)
        return conn
    if mode == "own" and pid == "zoho_crm":
        conn["access_token"] = _zoho_token(http, s.get("accounts_server", ""), {"grant_type": "refresh_token", "refresh_token": s.get("refresh_token", ""),
                                                                                "client_id": s.get("client_id", ""), "client_secret": s.get("client_secret", "")})["access_token"]
    elif mode == "own":
        conn["access_token"] = amazon_own_token(s, http) if pid == "amazon" else flipkart_own_token(s, http)
    else:
        tok, new = flowiq_token(api, pid, s.get("grant", ""))
        if new and new != s.get("grant"):
            accounts.update(cid, pid, secret={"grant": new})           # the platform rotated the sign-in: keep the new one
        conn["access_token"] = tok
    return conn
