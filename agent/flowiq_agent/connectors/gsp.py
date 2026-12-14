"""GST Suvidha Provider (GSP) clients used on this PC.

GspOwn    : the company's own GSP account - the agent calls the provider directly with that account's keys.
GspFlowIQ : FlowIQ's GSP account - each call goes through FlowIQ's pass-through, which adds FlowIQ's keys and hands the answer
            straight back. The taxpayer's session (from the OTP) is kept on this PC and sent with each call; FlowIQ stores none of it.

GSPs differ in their API paths; "generic" expects these JSON calls (most GSP wrappers offer them under their own paths):
  POST {base}/taxpayer/otp      {gstin, username}             -> {ref | txn}
  POST {base}/taxpayer/session  {gstin, username, otp, ref}   -> {session | auth_token, expires_at | expiry (seconds)}
  GET  {base}/returns/{kind}?gstin=&period=MMYYYY              -> the portal's JSON for that return (404 / empty = not filed)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from .base import ConnectorError, Http, SignInExpired, qs

PATHS = {"generic": {"otp": "/taxpayer/otp", "session": "/taxpayer/session", "ret": "/returns/{kind}"}}
RETURNS = ("gstr2b", "gstr1", "gstr3b")


def check_base(url: str) -> str:
    u = urlparse((url or "").strip().rstrip("/"))
    if u.scheme != "https" or not u.hostname:
        raise ValueError("Enter the GSP's API address, starting with https://")
    return f"https://{u.netloc}{u.path}"


def expired(expires_at: str) -> bool:
    try:
        t = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return False
    return t < datetime.now(t.tzinfo or None)


class GspOwn:
    def __init__(self, base: str, client_id: str, client_secret: str, provider: str = "generic", http: Http | None = None):
        self.base, self.p, self.http = check_base(base), PATHS.get(provider, PATHS["generic"]), http or Http(timeout=90, retries=2)
        self.h = {"client-id": client_id, "client-secret": client_secret, "Accept": "application/json"}

    def request_otp(self, gstin: str, username: str) -> str:
        r = self.http.request("POST", self.base + self.p["otp"], self.h, {"gstin": gstin, "username": username})
        return str(r.get("ref") or r.get("txn") or r.get("transaction_id") or "")

    def open_session(self, gstin: str, username: str, otp: str, ref: str) -> tuple[str, str]:
        try:
            r = self.http.request("POST", self.base + self.p["session"], self.h, {"gstin": gstin, "username": username, "otp": otp, "ref": ref, "txn": ref})
        except ConnectorError as e:
            if e.status in (400, 401, 403):
                raise ConnectorError("The GST Portal did not accept the OTP", e.status) from None
            raise
        session = str(r.get("session") or r.get("auth_token") or r.get("token") or "")
        if not session:
            raise ConnectorError("The GST Portal did not accept the OTP")
        if r.get("expires_at"):
            exp = str(r["expires_at"])
        else:
            secs = float(r.get("expiry") or r.get("expires_in") or 0) or 6 * 3600
            exp = (datetime.now(timezone.utc) + timedelta(seconds=secs)).isoformat(timespec="seconds")
        return session, exp

    def fetch_return(self, session: str, gstin: str, username: str, kind: str, period: str):
        try:
            r = self.http.request("GET", f"{self.base}{self.p['ret'].format(kind=kind)}?{qs({'gstin': gstin, 'period': period})}",
                                  {**self.h, "auth-token": session, "username": username, "gstin": gstin})
        except ConnectorError as e:
            if e.status == 404:
                return None                                      # not filed / not generated yet
            if e.status in (401, 403):
                raise SignInExpired("the GST Portal session has ended - verify a new OTP in FlowIQ Agent > Connections", e.status) from None
            raise
        data = r.get("data", r) if isinstance(r, dict) else r
        return data or None


class GspFlowIQ:
    """Through FlowIQ's pass-through (agent-authenticated). The `grant` FlowIQ returns at sign-in is opaque to the agent."""
    def __init__(self, api):
        if api is None:
            raise ConnectorError("Sign in with FlowIQ needs this computer connected to FlowIQ (step 1)")
        self.api = api

    def _call(self, path: str, body: dict, timeout: int = 60) -> dict:
        from ..api import ApiError
        try:
            return self.api.call("POST", path, body, retries=1, timeout=timeout)
        except ApiError as e:
            if e.status in (401, 403, 412):
                raise SignInExpired("the GST Portal session has ended - verify a new OTP in FlowIQ Agent > Connections", e.status) from None
            raise ConnectorError(str(e).split(": ", 1)[-1][:200] or "FlowIQ could not reach the GST provider", e.status) from None

    def request_otp(self, gstin: str, username: str) -> str:
        return str(self._call("/api/agent/connectors/gst/otp", {"gstin": gstin, "username": username}).get("ref", ""))

    def open_session(self, gstin: str, username: str, otp: str, ref: str) -> tuple[str, str]:
        from ..api import ApiError
        try:
            r = self.api.call("POST", "/api/agent/connectors/gst/session", {"gstin": gstin, "username": username, "otp": otp, "ref": ref}, retries=0)
        except ApiError as e:
            raise ConnectorError(str(e).split(": ", 1)[-1][:200] or "The GST Portal did not accept the OTP", e.status) from None
        return str(r["secret"]), str((r.get("options") or {}).get("session_expires_at", ""))

    def fetch_return(self, grant: str, kind: str, period: str):
        return self._call("/api/agent/connectors/gst/return", {"secret": grant, "return": kind, "period": period}, timeout=120).get("data")

