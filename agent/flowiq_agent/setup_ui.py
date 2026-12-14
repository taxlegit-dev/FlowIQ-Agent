"""Local setup page (http://127.0.0.1:47321): pair with FlowIQ, connect TallyPrime (local or server mode), pick companies,
add folders, and connect marketplaces / the GST Portal (sign-ins kept encrypted on this PC). Bound to loopback only; every API call needs the per-session token, and Host / Origin are checked so other
websites cannot drive it (CSRF / DNS rebinding)."""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import connectors, secure_store, sources, tally, workspace
from .connectors import accounts, auth
from .connectors.base import ConnectorError
from .connectors.catalog import CATALOG
from .api import Api, ApiError, check_base_url

log = logging.getLogger("flowiq.setup")
PORT = int(os.environ.get("FLOWIQ_SETUP_PORT", "47321"))
BROWSE_TIMEOUT_S = 300
PASTE_HINT = ("Paste the folder's path instead: open the folder in File Explorer, click the address bar, copy the path and paste "
              "it into the Folder box.")
# The picker: a hidden top-most owner window so the dialog opens in front of the browser; root "This PC"; opens on Documents.
# If the classic .NET dialog cannot open, the Windows shell's own folder dialog is tried. Output: PATH:<path> | CANCELLED.
BROWSE_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
try {
  Add-Type -AssemblyName System.Windows.Forms, System.Drawing
  [System.Windows.Forms.Application]::EnableVisualStyles()
  $o = New-Object System.Windows.Forms.Form
  $o.TopMost = $true; $o.ShowInTaskbar = $false; $o.Opacity = 0
  $o.StartPosition = 'CenterScreen'; $o.Size = New-Object System.Drawing.Size(1, 1)
  $o.Show(); $o.Activate()
  $d = New-Object System.Windows.Forms.FolderBrowserDialog
  $d.RootFolder = [System.Environment+SpecialFolder]::MyComputer
  $d.Description = 'Choose a folder for FlowIQ to read (it is only read, never changed)'
  $d.ShowNewFolderButton = $false
  $docs = [Environment]::GetFolderPath('MyDocuments')
  if (-not $docs -and $env:USERPROFILE) { $docs = Join-Path $env:USERPROFILE 'Documents' }
  if ($docs -and (Test-Path -LiteralPath $docs)) { $d.SelectedPath = $docs }
  $r = $d.ShowDialog($o)
  $o.Close()
  if ($r -eq [System.Windows.Forms.DialogResult]::OK -and $d.SelectedPath) { Write-Output ('PATH:' + $d.SelectedPath) } else { Write-Output 'CANCELLED' }
} catch {
  $first = $_.Exception.Message
  try {
    $f = (New-Object -ComObject Shell.Application).BrowseForFolder(0, 'Choose a folder for FlowIQ to read', 0x51, 17)
    if ($f) { Write-Output ('PATH:' + $f.Self.Path) } else { Write-Output 'CANCELLED' }
  } catch {
    [Console]::Error.WriteLine($first + ' | ' + $_.Exception.Message)
    exit 2
  }
}
"""


def parse_browse(code: int, out: str, err: str) -> dict:
    """PowerShell's answer -> {"path"} or {"path": "", "cancelled": True}; a failure becomes a clear error, never "no folder"."""
    lines = [x.strip() for x in (out or "").splitlines() if x.strip()]
    hit = next((x[5:].strip() for x in reversed(lines) if x.startswith("PATH:")), "")
    if hit:
        return {"path": hit}
    if code == 0 and "CANCELLED" in lines:
        return {"path": "", "cancelled": True}
    why = next((x.strip() for x in reversed((err or "").splitlines()) if x.strip()), "") or f"exit code {code}"
    why = re.sub(r"\s+", " ", why)[:160]
    raise ValueError(f"The folder picker could not open on this PC ({why}). " + PASTE_HINT)
PAGE = (Path(__file__).parent / "setup_page.html").read_text(encoding="utf-8")


class Setup:
    def __init__(self, agent):
        self.agent, self.token = agent, secrets.token_urlsafe(32)
        self.pairing: dict = {}
        self.signins: dict[str, dict] = {}         # "<company>/<connector>" -> {status, url, error} ("Sign in with FlowIQ" in progress)
        self.gst_pending: dict[str, dict] = {}     # company -> GST OTP requested, waiting for the code (memory only)

    # -- actions ---------------------------------------------------------------------------------------------------
    def state(self, _):
        s = secure_store.load()
        return {"server": s.get("server", ""), "paired": bool(s.get("token")), "agent_name": s.get("agent_name", ""),
                "pairing": {k: self.pairing.get(k) for k in ("user_code", "verification_uri", "status")} if self.pairing else None,
                "tally": s.get("tally"), "last_probe": self.agent.last_probe,
                "companies": [dict(c, tally_write=c["company_key"] in workspace.tally_write_enabled()) for c in s.get("companies", [])],
                "sources": {cid: [dict(x, **sources.status(cid, x["id"], workspace.company_dir(cid) / "evidence")) for x in sources.with_ids(cid, lst)]
                            for cid, lst in s.get("sources", {}).items()},
                "connectors": self._connectors_state(s)}

    # -- connections (marketplaces, GST Portal) ----------------------------------------------------------------------
    def _connectors_state(self, s: dict) -> dict:
        """Catalogue, each company's connected accounts (never a sign-in) and the engine's suggestions for it."""
        out = {}
        for c in s.get("companies", []):
            cid = c["company_key"]
            sug = connectors.suggestions(cid)
            out[cid] = {"accounts": {pid: accounts.public(r) for pid, r in accounts.records(cid).items()},
                        "suggestions": [{k: x.get(k) for k in ("connector", "strength", "reason", "use_cases_to_switch_on", "blocked_use_cases")}
                                        for x in sug.get("suggestions", [])],
                        "suggested_at": sug.get("as_of", ""), "fetching": self.agent.fetching.get(cid, ""),
                        "signins": {k.split("/", 1)[1]: v for k, v in self.signins.items() if k.startswith(cid + "/")},
                        "gst_pending": {k: self.gst_pending[cid][k] for k in ("gstin", "mode")} if cid in self.gst_pending else None}
        return {"catalog": CATALOG, "can_flowiq": bool(s.get("token")), "companies": out}

    def _company(self, b) -> str:
        cid = b.get("company_key")
        if cid not in {c["company_key"] for c in secure_store.load().get("companies", [])}:
            raise ValueError("Choose one of the connected companies.")
        return cid

    @staticmethod
    def _provider(b) -> str:
        pid = b.get("provider")
        if pid not in CATALOG:
            raise ValueError("unknown connector")
        return pid

    def _connected(self, cid: str, pid: str) -> None:
        connectors.record(cid)
        self._push()
        self.agent.fetch_connectors(cid, [pid])          # fetch its data now, not at the next run

    def connect_own(self, b):
        cid, pid = self._company(b), self._provider(b)
        rec = auth.connect_own(cid, pid, b.get("fields") or {})
        self._connected(cid, pid)
        return {"saved": True, "account": rec}

    def signin(self, b):
        cid, pid = self._company(b), self._provider(b)
        r = auth.flowiq_start(self.agent.client(), cid, pid)
        key = f"{cid}/{pid}"
        st = {"status": "waiting", "url": r["authorize_url"], "error": ""}
        self.signins[key] = st
        threading.Thread(target=self._poll_signin, args=(key, cid, pid, r["state"], int(r.get("expires_in", 900))), daemon=True).start()
        try:
            webbrowser.open(r["authorize_url"])
        except Exception:
            pass
        return {"authorize_url": r["authorize_url"]}

    def _poll_signin(self, key: str, cid: str, pid: str, state: str, ttl: int):
        st = self.signins.get(key)
        deadline = time.time() + ttl
        while time.time() < deadline and self.signins.get(key) is st:
            time.sleep(3)
            client = self.agent.client()
            if client is None:
                continue
            try:
                rec = auth.flowiq_pickup(client, cid, pid, state)
            except ValueError as e:
                st.update(status="failed", error=str(e))
                return
            except ApiError as e:
                if e.status in (400, 404, 410):
                    st.update(status="failed", error="The sign-in expired - try again.")
                    return
                continue
            if rec:
                st.update(status="connected")
                self._connected(cid, pid)
                return
        if st.get("status") == "waiting":
            st.update(status="failed", error="The sign-in was not finished within the time allowed - try again.")

    def gst_otp(self, b):
        cid = self._company(b)
        self.gst_pending[cid] = auth.gst_request_otp(self.agent.client(), cid, b.get("mode", ""), b.get("gstin", ""), b.get("username", ""), b.get("fields"))
        return {"sent": True}

    def gst_verify(self, b):
        cid = self._company(b)
        pending = self.gst_pending.get(cid)
        if not pending:
            raise ValueError("Request the OTP first.")
        rec = auth.gst_verify(self.agent.client(), pending, b.get("otp", ""))
        self.gst_pending.pop(cid, None)
        self._connected(cid, "gst_portal")
        return {"saved": True, "account": rec}

    def disconnect(self, b):
        cid, pid = self._company(b), self._provider(b)
        accounts.remove(cid, pid)
        self.signins.pop(f"{cid}/{pid}", None)
        if pid == "gst_portal":
            self.gst_pending.pop(cid, None)
        connectors.record(cid)
        self._push()
        self.agent.ev_force = True                       # its folder stops being read
        self.agent.evidence_wake.set()
        return {"saved": True}

    def fetch_now(self, b):
        cid = self._company(b)
        if not connectors.connected(cid):
            raise ValueError("Nothing is connected for this company yet.")
        self.agent.fetch_connectors(cid, [self._provider(b)] if b.get("provider") else None)
        return {"started": True}

    def pair(self, b):
        server = check_base_url(b.get("server", ""))
        name = (b.get("agent_name") or os.environ.get("COMPUTERNAME") or "FlowIQ agent")[:60]
        r = Api(server).call("POST", "/api/agent/pair/start", {"agent_name": name})
        self.pairing = {"server": server, "name": name, "status": "waiting", **r}
        threading.Thread(target=self._poll_pairing, daemon=True).start()
        try:
            webbrowser.open(r["verification_uri_complete"])
        except Exception:
            pass
        return {"user_code": r["user_code"], "verification_uri": r["verification_uri"]}

    def _poll_pairing(self):
        p = self.pairing
        deadline = time.time() + int(p.get("expires_in", 600))
        while time.time() < deadline and self.pairing is p:
            time.sleep(max(3, int(p.get("interval", 5))))
            try:
                r = Api(p["server"]).call("POST", "/api/agent/pair/poll", {"device_code": p["device_code"]}, retries=1)
            except ApiError as e:
                if e.status in (400, 404, 410):
                    p["status"] = "expired"
                    return
                continue
            if r.get("status") == "approved":
                secure_store.update(server=p["server"], token=r["token"], agent_id=r["agent_id"], agent_name=p["name"])
                p["status"] = "paired"
                return
            if r.get("status") in ("denied", "expired"):
                p["status"] = r["status"]
                return
        p["status"] = "expired"

    def detect(self, b):
        res = tally.detect_local(tally.validate_port(b.get("port") or tally.DEFAULT_PORT))
        self.agent.last_probe = res.to_dict()
        return res.to_dict()

    def test(self, b):
        try:
            ep = tally.endpoint(b.get("mode"), b.get("host"), b.get("port") or tally.DEFAULT_PORT, b.get("allow_public", False))
        except tally.TallyConfigError as e:
            return {"ok": False, "code": e.code, "message": str(e), "fix": tally.FIXES.get(e.code, ""), "companies": []}
        res = tally.probe(ep)
        self.agent.last_probe = res.to_dict()
        return res.to_dict()

    def save_tally(self, b):
        res = self.detect(b) if b.get("mode") == "local" else self.test(b)
        if not res["ok"]:
            return {"saved": False, **res}
        open_names = {c["name"] for c in res["companies"]}
        chosen = [n for n in b.get("companies", []) if n in open_names]
        if not chosen:
            return {"saved": False, "ok": False, "message": "Select at least one company that is open in TallyPrime."}
        ep = res["endpoint"]
        companies = [{"tally_name": n, "company_key": tally.company_key(n)} for n in chosen]
        secure_store.update(tally={"mode": ep["mode"], "host": ep["host"], "port": ep["port"], "allow_public": bool(b.get("allow_public"))},
                            companies=companies)
        workspace.install()
        workspace.write_companies(companies)
        for c in companies:
            workspace.set_tally_write(c["company_key"], c["tally_name"] in set(b.get("tally_write", [])))
        self._push()
        return {"saved": True, "companies": companies}

    def add_source(self, b):
        """Any folder on this PC or a network share, any name: the folder's path identifies it (its id), the name is a label."""
        cid = b.get("company_key")
        if cid not in {c["company_key"] for c in secure_store.load().get("companies", [])}:
            raise ValueError("Choose one of the connected companies.")
        folder = sources.check_folder(b.get("path", ""))
        if any(x.get("id") == sources.source_id(cid, str(folder)) for x in sources.with_ids(cid, secure_store.load().get("sources", {}).get(cid, []))):
            raise ValueError("That folder is already added for this company.")
        label = sources.label_ok(b.get("label", "") or folder.name)
        sid = sources.source_id(cid, str(folder))
        s = secure_store.load()
        lst = [x for x in sources.with_ids(cid, s.get("sources", {}).get(cid, [])) if x["id"] != sid]
        lst.append({"id": sid, "label": label, "path": str(folder), "added_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        s.setdefault("sources", {})[cid] = lst
        secure_store.save(s)
        self._push()
        self.agent.ev_force = True                # read the new folder now, not at the next check
        self.agent.evidence_wake.set()
        return {"saved": True, "id": sid}

    def remove_source(self, b):
        s = secure_store.load()
        cid = b.get("company_key")
        key = b.get("id") or ""
        s.setdefault("sources", {})[cid] = [x for x in sources.with_ids(cid, s["sources"].get(cid, []))
                                            if not (x["id"] == key or (not key and x.get("label") == b.get("label")))]
        secure_store.save(s)
        self._push()
        self.agent.ev_force = True
        self.agent.evidence_wake.set()
        return {"saved": True}

    def browse(self, _):
        """Windows' own folder picker, on this PC's screen, in front of the browser. Starts at "This PC" (not Desktop, which
        cannot be resolved on some PCs, e.g. with OneDrive-redirected folders) and opens on Documents. Any failure is reported
        with its reason - never as "no folder chosen". Nothing is added until the owner clicks Add folder."""
        if os.name != "nt":
            raise ValueError("Type or paste the folder's path (the folder picker opens on Windows only).")
        try:
            p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass", "-Command", BROWSE_PS],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=BROWSE_TIMEOUT_S,
                               creationflags=0x08000000)
        except subprocess.TimeoutExpired:
            raise ValueError("No folder was chosen within 5 minutes. Click Browse again, or paste the folder's path.") from None
        except OSError:
            raise ValueError("The folder picker could not start on this PC. " + PASTE_HINT) from None
        return parse_browse(p.returncode, p.stdout, p.stderr)

    def unpair(self, _):
        secure_store.update(token=None, agent_id=None)
        return {"paired": False}

    def _push(self):
        c = self.agent.client()
        if c:
            try:
                self.agent.heartbeat(c, force_probe=True)
            except ApiError as e:
                log.warning("heartbeat after setup change failed: %s", e)

    ROUTES = {"/api/state": "state", "/api/pair": "pair", "/api/tally/detect": "detect", "/api/tally/test": "test",
              "/api/tally/save": "save_tally", "/api/sources/add": "add_source", "/api/sources/remove": "remove_source",
              "/api/sources/browse": "browse", "/api/unpair": "unpair",
              "/api/connectors/own": "connect_own", "/api/connectors/signin": "signin", "/api/connectors/gst/otp": "gst_otp",
              "/api/connectors/gst/verify": "gst_verify", "/api/connectors/disconnect": "disconnect", "/api/connectors/fetch": "fetch_now"}


def serve(agent, open_browser: bool = True) -> ThreadingHTTPServer:
    st = Setup(agent)
    allowed_hosts = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}

    class H(BaseHTTPRequestHandler):
        server_version = "FlowIQAgent"

        def log_message(self, *_):
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            for k, v in (("Content-Type", ctype), ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"),
                         ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                         ("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _guard(self) -> bool:
            origin = self.headers.get("Origin")
            if self.headers.get("Host") not in allowed_hosts or (origin and origin.split("//")[-1] not in allowed_hosts):
                self._send(403, b'{"error":"forbidden"}', "application/json")
                return False
            return True

        def do_GET(self):
            if not self._guard():
                return
            if self.path.split("?")[0] == "/":
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if not self._guard():
                return
            if not hmac.compare_digest(self.headers.get("X-FlowIQ-Token", ""), st.token):
                return self._send(401, b'{"error":"session expired: reopen setup from the FlowIQ agent"}', "application/json")
            fn = Setup.ROUTES.get(self.path)
            if not fn:
                return self._send(404, b'{"error":"not found"}', "application/json")
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 64_000)
                body = json.loads(self.rfile.read(n) or b"{}")
                self._send(200, json.dumps(getattr(st, fn)(body)).encode(), "application/json")
            except (ValueError, tally.TallyConfigError, ApiError, ConnectorError) as e:
                self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")
            except Exception as e:
                log.exception("setup %s failed", fn)
                self._send(500, json.dumps({"error": f"agent error ({type(e).__name__})"}).encode(), "application/json")

    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    threading.Thread(target=srv.serve_forever, daemon=True, name="setup-ui").start()
    url = f"http://127.0.0.1:{PORT}/#t={st.token}"
    log.info("setup page ready at http://127.0.0.1:%s", PORT)
    if open_browser:
        webbrowser.open(url)
    srv.setup_url = url
    return srv
