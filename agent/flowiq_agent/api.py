"""HTTPS client for the FlowIQ backend. Outbound only: the agent never opens a port to the internet."""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from . import __version__

log = logging.getLogger("flowiq.api")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status


def check_base_url(url: str) -> str:
    u = urlparse((url or "").strip().rstrip("/"))
    local = u.hostname in ("localhost", "127.0.0.1")
    if u.scheme != "https" and not (local and u.scheme == "http"):
        raise ValueError("The FlowIQ server address must start with https://")
    if not u.hostname or u.path not in ("", "/") or u.query:
        raise ValueError("Enter only the FlowIQ address, for example https://app.flowiq.in")
    return f"{u.scheme}://{u.netloc}"


class Api:
    def __init__(self, base_url: str, token: str | None = None, timeout: int = 30):
        self.base, self.token, self.timeout = check_base_url(base_url), token, timeout

    def call(self, method: str, path: str, body: dict | None = None, retries: int = 3, timeout: int | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json", "User-Agent": f"FlowIQ-Agent/{__version__}"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        for attempt in range(retries + 1):
            req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                msg = _err(e)
                if e.code < 500 and e.code != 429:
                    raise ApiError(e.code, msg) from None
                last = ApiError(e.code, msg)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = ApiError(0, f"network: {getattr(e, 'reason', e)}")
            if attempt < retries:
                time.sleep(min(2 ** attempt, 20))
        raise last


def _err(e: urllib.error.HTTPError) -> str:
    try:
        return json.loads(e.read() or b"{}").get("error", e.reason)
    except ValueError:
        return str(e.reason)


def put_bytes(url: str, data: bytes, timeout: int = 600) -> None:
    req = urllib.request.Request(url, data=data, method="PUT", headers={"Content-Type": "application/octet-stream"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status not in (200, 204):
            raise ApiError(r.status, "upload failed")


def get_bytes(url: str, limit: int = 2 * 1024 ** 3, timeout: int = 600) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        out = bytearray()
        while chunk := r.read(1 << 20):
            out += chunk
            if len(out) > limit:
                raise ApiError(413, "download too large")
        return bytes(out)
