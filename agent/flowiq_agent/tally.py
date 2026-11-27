"""TallyPrime connection for both modes, through ONE connector.

Local mode : TallyPrime on this PC, detected automatically at localhost:9000 (127.0.0.1 as fallback).
Server mode: TallyPrime on another machine; the user enters the IP / hostname and port (default 9000).

Both modes build a TallyEndpoint and use the same steps: validate -> TCP connect -> verify the Tally XML/HTTP service ->
fetch open companies (through the existing read-only connector, scripts/tally_connector.py). The fetch scripts get the
same endpoint through TALLY_HOST / TALLY_PORT, which the existing connector already reads, so the existing automation is
untouched. Every failure is classified with a plain-language fix; nothing is guessed.
"""
from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import time
from dataclasses import asdict, dataclass, field
from typing import Literal

DEFAULT_PORT = 9000
LOCAL_HOSTS = ("localhost", "127.0.0.1")
_HOST_RE = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$")

FIXES = {
    "invalid_config": "Check the server address and port.",
    "dns": "The server name could not be found. Check the spelling, or use the server's IP address.",
    "refused": "Nothing is listening on that port. Open TallyPrime and enable F1 > Settings > Connectivity > "
               "Client/Server configuration > TallyPrime acts as: Server (or Both), Port 9000, then restart TallyPrime.",
    "timeout": "No answer in time. Check that the server is on, the port is allowed in its firewall, and you are on the same "
               "network or VPN. Close any open dialog box in TallyPrime.",
    "unreachable": "The network path to the server is not available. Check the network or VPN connection.",
    "not_tally": "Something answered on that port, but it is not TallyPrime. Check the port number in TallyPrime's Connectivity settings.",
    "no_company": "TallyPrime is running but no company is open. Open (load) the company in TallyPrime.",
    "tally_error": "TallyPrime returned an error. Close any open dialog in TallyPrime and try again.",
    "public_address": "This address is on the public internet. Tally's port has no encryption or password: connect over a VPN "
                      "or install the FlowIQ agent on the Tally server itself, then use local mode.",
}


class TallyConfigError(ValueError):
    def __init__(self, message: str, code: str = "invalid_config"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TallyEndpoint:
    mode: Literal["local", "server"]
    host: str
    port: int = DEFAULT_PORT
    timeout: int = 180            # for data fetches; probes use short timeouts
    allow_public: bool = False

    def env(self) -> dict[str, str]:
        return {"TALLY_HOST": self.host, "TALLY_PORT": str(self.port)}

    def cfg(self, timeout: int | None = None) -> dict:
        """Config dict in the shape the existing connector's post() expects."""
        return {"host": self.host, "port": self.port, "timeout": timeout or self.timeout, "retries": 1, "pause": 0.0}


@dataclass
class ProbeResult:
    ok: bool
    code: str = "ok"
    message: str = ""
    fix: str = ""
    endpoint: dict = field(default_factory=dict)
    companies: list[dict] = field(default_factory=list)
    latency_ms: int = 0
    checked_at: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def validate_host(host: str) -> str:
    h = (host or "").strip()
    if not h:
        raise TallyConfigError("Enter the Tally server's IP address or hostname.")
    if any(c in h for c in "/@?#\\ ") or "://" in h:
        raise TallyConfigError("Enter only the address (for example 192.168.1.20 or tally-server), without http:// or a path.")
    try:
        return str(ipaddress.ip_address(h.strip("[]")))
    except ValueError:
        pass
    if not _HOST_RE.match(h):
        raise TallyConfigError("That is not a valid hostname.")
    return h.lower()


def validate_port(port) -> int:
    try:
        p = int(str(port).strip() or DEFAULT_PORT)
    except ValueError:
        raise TallyConfigError("The port must be a number (TallyPrime's default is 9000).") from None
    if not 1 <= p <= 65535:
        raise TallyConfigError("The port must be between 1 and 65535.")
    return p


def _resolve(host: str, port: int) -> list[str]:
    return sorted({ai[4][0] for ai in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})


def is_public(addresses: list[str]) -> bool:
    for a in addresses:
        ip = ipaddress.ip_address(a.split("%")[0])
        if not (ip.is_private or ip.is_loopback or ip.is_link_local):
            return True
    return False


def endpoint(mode: str, host: str | None = None, port=DEFAULT_PORT, allow_public: bool = False) -> TallyEndpoint:
    if mode == "local":
        h = (host or "localhost").strip().lower()
        if h not in LOCAL_HOSTS:
            raise TallyConfigError("Local mode connects only to this PC (localhost). Use server mode for another machine.")
        return TallyEndpoint("local", h, validate_port(port))
    if mode == "server":
        return TallyEndpoint("server", validate_host(host or ""), validate_port(port), allow_public=bool(allow_public))
    raise TallyConfigError("Choose local or server mode.")


def _fail(ep: TallyEndpoint, code: str, message: str, t0: float) -> ProbeResult:
    return ProbeResult(False, code, message, FIXES.get(code, ""), _public(ep), latency_ms=int((time.monotonic() - t0) * 1000),
                       checked_at=time.strftime("%Y-%m-%dT%H:%M:%S"))


def _public(ep: TallyEndpoint) -> dict:
    return {"mode": ep.mode, "host": ep.host, "port": ep.port}


def probe(ep: TallyEndpoint, connector=None, connect_timeout: float = 4.0, http_timeout: float = 8.0) -> ProbeResult:
    """Test connectivity, verify the Tally XML/HTTP service and list open companies. Never raises."""
    t0 = time.monotonic()
    try:
        addrs = _resolve(ep.host, ep.port)
    except socket.gaierror:
        return _fail(ep, "dns", f"Could not find '{ep.host}'.", t0)
    if ep.mode == "server" and is_public(addrs) and not ep.allow_public:
        return _fail(ep, "public_address", f"{ep.host} is a public internet address.", t0)
    try:
        socket.create_connection((ep.host, ep.port), timeout=connect_timeout).close()
    except ConnectionRefusedError:
        return _fail(ep, "refused", f"Connection refused at {ep.host}:{ep.port}.", t0)
    except (socket.timeout, TimeoutError):
        return _fail(ep, "timeout", f"No answer from {ep.host}:{ep.port} within {connect_timeout:.0f}s.", t0)
    except OSError as e:
        return _fail(ep, "unreachable", f"{ep.host}:{ep.port} is not reachable ({e.strerror or type(e).__name__}).", t0)

    try:                                                   # TallyPrime answers a plain GET with "<RESPONSE>TallyPrime Server is Running</RESPONSE>"
        c = http.client.HTTPConnection(ep.host, ep.port, timeout=http_timeout)
        c.request("GET", "/")
        body = c.getresponse().read(4096).decode("utf-8", "replace")
        c.close()
    except (socket.timeout, TimeoutError):
        return _fail(ep, "timeout", "The port accepted the connection but did not answer the HTTP check.", t0)
    except (OSError, http.client.HTTPException):
        return _fail(ep, "not_tally", "The service on that port did not answer like TallyPrime.", t0)
    if "tally" not in body.lower():
        return _fail(ep, "not_tally", "The service on that port is not TallyPrime's XML server.", t0)

    try:
        tc = connector or _connector()
        rows = tc.cmd_companies(ep.cfg(timeout=30), quiet=True)
    except Exception as e:                                 # connector errors carry their own fix text
        msg = str(e)
        code = "timeout" if "did not answer" in msg else "tally_error"
        res = _fail(ep, code, msg[:300], t0)
        res.fix = getattr(e, "fix", "") or res.fix
        return res
    companies = [{"name": r["NAME"].strip(), "books_from": tc.tdate(r.get("BOOKSFROM")) or ""} for r in rows if r.get("NAME", "").strip()]
    if not companies:
        return _fail(ep, "no_company", "TallyPrime is running, but no company is open.", t0)
    return ProbeResult(True, "ok", f"Connected to TallyPrime at {ep.host}:{ep.port}.", "", _public(ep), companies,
                       int((time.monotonic() - t0) * 1000), time.strftime("%Y-%m-%dT%H:%M:%S"))


def detect_local(port: int = DEFAULT_PORT, connector=None) -> ProbeResult:
    """Local mode: try localhost, then 127.0.0.1 (some PCs resolve localhost to IPv6 while Tally listens on IPv4)."""
    last = None
    for h in LOCAL_HOSTS:
        last = probe(TallyEndpoint("local", h, port), connector=connector)
        if last.ok or last.code in ("no_company", "tally_error"):
            return last
    return last


def _connector():
    from . import workspace
    return workspace.legacy_module("tally_connector")


def company_key(tally_name: str) -> str:
    """Same id the existing scripts use for a company folder (tally_connector.safe_name / common.safe_name)."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", tally_name).strip("_")[:80]
