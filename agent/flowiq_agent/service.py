"""The agent's background loop: heartbeat, jobs and web-app requests. Outbound HTTPS only."""
from __future__ import annotations

import logging
import os
import platform
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import __version__, connectors, jobs, local, relay, secure_store, sources, tally, workspace
from .api import Api, ApiError

log = logging.getLogger("flowiq.agent")
HEARTBEAT_S, JOBS_S, RELAY_S, PROBE_S = 60, 15, 0.3, 300   # relay: the server holds each request open (long poll)
EVIDENCE_S = 90          # folder check; a change is sent once it has stayed the same for one check (files finished copying)


class Agent:
    def __init__(self):
        self.stop = threading.Event()
        self.last_probe: dict = {}
        self._probe_at = 0.0
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="relay")
        self.job_wake = threading.Event()          # FlowIQ queued a job for this agent: look for it now, not in 15 s
        self.evidence_wake = threading.Event()     # a folder was added or removed in setup: check the folders now
        self.ev_force = False
        self._ev_seen: dict[str, str] = {}         # company -> last folder state seen (for the "stayed the same" check)
        self._ev_sent: dict[str, tuple[str, float]] = {}   # company -> (state requested, when)
        self._cx_sent = ""                         # connections status last sent to FlowIQ
        self.fetching: dict[str, str] = {}         # company -> "running" | message of the last "Fetch now" (setup page)
        local.set_notifier(self._notify_changed)

    def _notify_changed(self, company_key: str, what: str) -> None:
        client = self.client()
        if client:
            client.call("POST", "/api/agent/changed", {"company_key": company_key, "what": what}, retries=1)

    # -- settings -------------------------------------------------------------------------------------------------
    @property
    def settings(self) -> dict:
        return secure_store.load()

    def client(self) -> Api | None:
        s = self.settings
        return Api(s["server"], s["token"]) if s.get("server") and s.get("token") else None

    def endpoint(self) -> tally.TallyEndpoint | None:
        t = self.settings.get("tally")
        if not t:
            return None
        try:
            return tally.endpoint(t["mode"], t.get("host"), t.get("port", tally.DEFAULT_PORT), t.get("allow_public", False))
        except tally.TallyConfigError:
            return None

    def companies(self) -> set[str]:
        return {c["company_key"] for c in self.settings.get("companies", [])}

    # -- loops ----------------------------------------------------------------------------------------------------
    def heartbeat(self, client: Api, force_probe: bool = False) -> None:
        ep = self.endpoint()
        if ep and (force_probe or time.time() - self._probe_at > PROBE_S):
            self.last_probe = tally.probe(ep).to_dict()
            self._probe_at = time.time()
        s = self.settings
        client.call("POST", "/api/agent/heartbeat", {
            "version": __version__, "os": f"{platform.system()} {platform.release()}",
            "tally": {"configured": bool(ep), "mode": ep.mode if ep else None, "host": ep.host if ep else None, "port": ep.port if ep else None,
                      "ok": self.last_probe.get("ok", False), "code": self.last_probe.get("code"), "message": self.last_probe.get("message"),
                      "open_companies": [c["name"] for c in self.last_probe.get("companies", [])], "checked_at": self.last_probe.get("checked_at")},
            "companies": [{"tally_name": c["tally_name"], "company_key": c["company_key"],
                           "tally_write": c["company_key"] in workspace.tally_write_enabled()} for c in s.get("companies", [])],
            "sources": [{"company_key": k, "kind": "folder", "label": x["label"]} for k, v in s.get("sources", {}).items() for x in v],
        })
        sig = connectors.signature()
        if sig != self._cx_sent:                   # a connection was added, removed or changed status on this PC
            connectors.report(client, self.companies())
            self._cx_sent = sig

    # -- connections (setup page) -----------------------------------------------------------------------------------
    def fetch_connectors(self, cid: str, providers: list[str] | None = None) -> None:
        """Fetch now, in the background: the connected accounts' new data, then ask FlowIQ to read it (no Tally fetch)."""
        if self.fetching.get(cid) == "running":
            return
        self.fetching[cid] = "running"

        def job():
            client = self.client()
            try:
                res = connectors.run_all(client, cid, providers)
                bad = [r for r in res if not r["ok"]]
                n = sum(r["files"] for r in res)
                self.fetching[cid] = (f"Fetched {n} file(s)." if not bad else f"{len(bad)} of {len(res)} could not fetch - see below.")
                if client:
                    connectors.report(client, self.companies())
                    self._cx_sent = connectors.signature()
                    if n:
                        client.call("POST", "/api/agent/evidence", {"company_key": cid}, retries=1)
                        self.fetching[cid] += " FlowIQ reads the new files now."
            except Exception as e:
                log.exception("fetch now failed")
                self.fetching[cid] = f"Fetch failed ({type(e).__name__}); see the agent log."
        threading.Thread(target=job, daemon=True, name="fetch-now").start()

    def _relay_one(self, client: Api, req: dict) -> None:
        if req.get("kind") == "wake":
            self.job_wake.set()
            try:
                client.call("POST", f"/api/agent/relay/{req['id']}", {"ok": True, "data": {}}, retries=1)
            except ApiError:
                pass
            return
        try:
            data = relay.handle(req["kind"], req.get("params") or {}, self.companies(), self.endpoint())
            body = {"ok": True, "data": data}
        except relay.RelayError as e:
            body = {"ok": False, "error": str(e)}
        except Exception as e:
            log.exception("relay %s failed", req.get("kind"))
            body = {"ok": False, "error": f"agent error ({type(e).__name__})"}
        try:
            client.call("POST", f"/api/agent/relay/{req['id']}", body, retries=1)
        except ApiError as e:
            log.warning("relay reply failed: %s", e)

    def _loop(self, every: float, fn, wake: threading.Event | None = None) -> None:
        backoff = every
        while not self.stop.is_set():
            client = self.client()
            if client is None:
                self.stop.wait(5)
                continue
            try:
                fn(client)
                backoff = every
            except ApiError as e:
                if e.status == 401:
                    log.error("FlowIQ rejected this agent (unpaired or revoked); pair it again in setup")
                    secure_store.update(token=None)
                backoff = min(backoff * 2, 300)
                log.warning("%s: %s", fn.__name__, e)
            except Exception:
                log.exception("%s crashed", fn.__name__)
                backoff = min(backoff * 2, 300)
            if wake is not None:
                wake.wait(backoff)
                wake.clear()
            else:
                self.stop.wait(backoff)

    def _jobs(self, client: Api) -> None:
        job = client.call("POST", "/api/agent/jobs/next", {}).get("job")
        if job:
            jobs.execute(client, job, self.endpoint(), self.settings)
            self.stop.wait(0)        # immediately look for the next one

    def _relay(self, client: Api) -> None:
        for req in client.call("GET", "/api/agent/relay", retries=0, timeout=35).get("requests", []):
            self.pool.submit(self._relay_one, client, req)

    def _evidence(self, client: Api) -> None:
        """Watch the authorised folders. When a folder's files changed (new, edited, deleted) and have stopped changing, ask
        FlowIQ to read them now (an evidence run: no Tally fetch). The files are copied by that run, not here."""
        forced, self.ev_force = self.ev_force, False
        all_src = self.settings.get("sources", {})
        for cid in self.companies():
            lst = all_src.get(cid, [])
            ev = workspace.company_dir(cid) / "evidence"
            ids = sources.changed(cid, lst, ev)
            listed = {x.get("id") for x in jobs._read(ev / "_sources" / "sources.json", {}).get("sources", [])}
            ids += [x["id"] for x in sources.with_ids(cid, lst) if x["id"] not in listed]          # a folder added in setup
            known = {x["id"] for x in sources.with_ids(cid, lst)} | {x["id"] for x in connectors.folder_sources(cid)}
            gone = bool(listed - known)                                                            # a folder (or connection) removed in setup
            if not ids and not gone:
                self._ev_seen.pop(cid, None)
                continue
            sig = repr(sorted(ids)) + repr([sources.scan(sources.check_folder(x["path"])) for x in sources.with_ids(cid, lst)
                                            if x["id"] in ids and _ok_folder(x["path"])])
            stable = self._ev_seen.get(cid) == sig
            self._ev_seen[cid] = sig
            last = self._ev_sent.get(cid)
            if last and last[0] == sig and time.time() - last[1] < 1800:
                continue                                                   # already asked for this state
            if stable or forced:
                client.call("POST", "/api/agent/evidence", {"company_key": cid}, retries=1)
                self._ev_sent[cid] = (sig, time.time())
                log.info("folder change for %s sent to FlowIQ (%d folder(s))", cid, len(ids) or 1)

    def _beat(self, client: Api) -> None:
        self.heartbeat(client)

    def run(self) -> None:
        workspace.install()
        threads = [threading.Thread(target=self._loop, args=(s, f, w), daemon=True, name=f.__name__)
                   for s, f, w in ((HEARTBEAT_S, self._beat, None), (JOBS_S, self._jobs, self.job_wake), (RELAY_S, self._relay, None),
                                   (EVIDENCE_S, self._evidence, self.evidence_wake))]
        for t in threads:
            t.start()
        log.info("FlowIQ agent %s running (pid %s)", __version__, os.getpid())
        try:
            while not self.stop.is_set():
                self.stop.wait(1)
        except KeyboardInterrupt:
            self.stop.set()
        self.pool.shutdown(wait=False)


def _ok_folder(path: str) -> bool:
    try:
        sources.check_folder(path)
        return True
    except ValueError:
        return False
