"""Common parts of every third-party connector the agent runs (Amazon, Flipkart, GST Portal ...).

A connector fetches the platform's data ON THIS PC into  <agent home>/connectors/<company>/<connector>/  and labels each file
with its evidence type (.flowiq_types.json). That folder is then copied into the company's evidence like any folder the owner
added, so the engine reads it with no change to any use case; the labels tell it what each file is (no AI reading needed).

Connections are kept on THIS PC (accounts.py, in the agent's DPAPI-protected settings): the sign-in, the platform's data and
the fetch cursor never leave it. auth.py turns a stored sign-in into what one run needs (Ctx.conn): an access token, or for the
GST Portal a function that fetches one return. With "Sign in with FlowIQ" the FlowIQ server only signs the token renewal or the
GST Suvidha Provider call with FlowIQ's app keys and hands the answer straight back; it stores neither the sign-in nor the data.

To add a connector: a subclass with ID / LABEL and fetch(), registered in connectors/__init__.py, its entry in catalog.py
(what the owner sees and the fields of "use my own app"), its token logic in auth.py, and its block in the engine's
config/connectors.yaml (Tally signals for suggestions, evidence types it produces).
"""
from __future__ import annotations

import gzip
import json
import logging
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from .. import __version__, paths

log = logging.getLogger("flowiq.connectors")
HINTS = ".flowiq_types.json"          # file -> evidence type and period (a dot file: never copied itself, read by sources.mirror)


class ConnectorError(Exception):
    """Shown to the owner in Connections: keep it free of company data. status: the platform's HTTP status, when there was one."""
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class SignInExpired(ConnectorError):
    """The platform no longer accepts the stored sign-in: the owner connects again (the connection is marked expired)."""


def root(cid: str) -> Path:
    return paths.HOME / "connectors" / cid


@dataclass
class Ctx:
    cid: str
    conn: dict                                    # from auth.for_run: provider, mode, access_token | fetch_return, options
    out: Path
    api: object = None                            # FlowIQ API client (only "Sign in with FlowIQ" uses it, through auth.py)
    today: date = field(default_factory=date.today)
    state: dict = field(default_factory=dict)     # the connector's own cursor (what was fetched), kept on this PC
    written: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    deadline: float = 0.0
    account: dict = field(default_factory=dict)   # non-secret facts learnt while fetching (e.g. the Zoho organisation), kept on the connection

    @property
    def options(self) -> dict:
        return self.conn.get("options") or {}

    def time_left(self) -> float:
        return self.deadline - time.time() if self.deadline else 1e9


class Connector:
    ID = ""
    LABEL = ""
    BUDGET_S = 900                                # longest one run may spend on this connector (the rest continues next run)

    def fetch(self, ctx: Ctx) -> None:            # pragma: no cover - each connector
        raise NotImplementedError

    # -- months to fetch ---------------------------------------------------------------------------------------------
    @staticmethod
    def months(ctx: Ctx, back: int = 3, first_back: int = 12, done_key: str = "done_months") -> list[str]:
        """YYYY-MM to fetch: the first time the last `first_back` months, then the last `back` (still changing) plus any never
        fetched in between. Older months already fetched are not fetched again."""
        cur = ctx.today.replace(day=1)
        done = set(ctx.state.get(done_key, []))
        n = first_back if not done else max(back, first_back)
        out = []
        for i in range(n, -1, -1):
            y, m = cur.year, cur.month - i
            while m <= 0:
                y, m = y - 1, m + 12
            ym = f"{y:04d}-{m:02d}"
            if i <= back or ym not in done:
                out.append(ym)
        return out

    @staticmethod
    def month_range(ym: str) -> tuple[datetime, datetime]:
        y, m = map(int, ym.split("-"))
        a = datetime(y, m, 1)
        b = datetime(y + (m == 12), m % 12 + 1, 1) - timedelta(seconds=1)
        return a, min(b, datetime.now() - timedelta(minutes=5))


# -- files -----------------------------------------------------------------------------------------------------------
def write(ctx: Ctx, name: str, data: bytes, evidence_type: str, period: str = "") -> Path:
    """Write one file (replacing the same file from an earlier run) and label it."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:120]
    p = ctx.out / name
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(p)
    h = _read(ctx.out / HINTS, {"files": {}})
    h.setdefault("files", {})[name] = {"type": evidence_type, "period": period, "fetched_at": datetime.now().isoformat(timespec="seconds")}
    _write(ctx.out / HINTS, h)
    ctx.written.append(name)
    return p


def keep(ctx: Ctx, name: str, data: bytes) -> Path:
    """Keep a file on this PC beside the connector's folder, NOT given to the engine (e.g. the portal's raw JSON behind a summary)."""
    p = ctx.out.parent / f"_kept_{ctx.out.name}" / re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:120]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def write_csv(ctx: Ctx, name: str, rows: list[dict], cols: list[str], evidence_type: str, period: str = "") -> Path:
    import csv
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return write(ctx, name, buf.getvalue().encode("utf-8"), evidence_type, period)


def load_state(ctx: Ctx) -> None:
    ctx.state = _read(ctx.out / ".state.json", {})


def save_state(ctx: Ctx) -> None:
    _write(ctx.out / ".state.json", ctx.state)


def _read(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    t = p.with_suffix(p.suffix + ".tmp")
    t.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    t.replace(p)


# -- HTTP ------------------------------------------------------------------------------------------------------------
class Http:
    """Small HTTPS client with retries (429 / 5xx, honouring Retry-After) - replaceable in tests."""
    def __init__(self, timeout: int = 60, retries: int = 4):
        self.timeout, self.retries = timeout, retries

    def request(self, method: str, url: str, headers: dict | None = None, body=None, raw: bool = False):
        if not url.startswith("https://"):
            raise ConnectorError("only https addresses are used")
        data = None
        h = {"User-Agent": f"FlowIQ-Agent/{__version__}", **(headers or {})}
        if body is not None:
            data = json.dumps(body).encode() if not isinstance(body, (bytes, str)) else (body.encode() if isinstance(body, str) else body)
            h.setdefault("Content-Type", "application/json")
        last = None
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(url, data=data, method=method, headers=h)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    b = r.read()
                    if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                        b = gzip.decompress(b)
                    return b if raw else (json.loads(b) if b else {})
            except urllib.error.HTTPError as e:
                msg = (e.read() or b"")[:300].decode("utf-8", "replace")
                if e.code in (401, 403):
                    raise ConnectorError("the platform refused the sign-in: reconnect the account in FlowIQ Agent > Connections", e.code) from None
                if e.code != 429 and e.code < 500:
                    raise ConnectorError(f"the platform answered {e.code}", e.code) from None
                last = ConnectorError(f"the platform answered {e.code}", e.code)
                wait = float(e.headers.get("Retry-After") or 0) if e.headers else 0
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = ConnectorError(f"network: {getattr(e, 'reason', e)}")
                wait = 0
            if attempt < self.retries:
                time.sleep(wait or min(2 ** attempt + random.random(), 30))
        raise last


def qs(d: dict) -> str:
    return urllib.parse.urlencode({k: v for k, v in d.items() if v not in (None, "")}, doseq=True)
