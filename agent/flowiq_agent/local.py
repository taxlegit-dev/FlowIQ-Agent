"""Quick updates on this PC after an event (a message sent, a follow-up sent, a reply, a delivery status, a run stored).

The follow-up engine works out each action's next step from the follow-up rules in seconds; FlowIQ is then told that this
company changed, so open dashboards refresh at once. No company data leaves the PC: the notice carries the company key only.
Use-case detection and the review still run on the FlowIQ engine."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import workspace

log = logging.getLogger("flowiq.local")
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="local")
_locks: dict[str, threading.Lock] = {}
_pending: dict[str, bool] = {}
_notify = None                     # set by the service: fn(company_key, what) -> None


def results_lock(cid: str) -> threading.Lock:
    """Held while a run's results are written or the follow-up engine runs, so the two never interleave."""
    return _locks.setdefault(cid, threading.Lock())


def set_notifier(fn) -> None:
    global _notify
    _notify = fn


def changed(cid: str, what: str) -> None:
    if _notify:
        try:
            _notify(cid, what)
        except Exception as e:                  # the dashboard also refreshes on its own; never fail the event for this
            log.warning("change notice failed: %s", type(e).__name__)


def refresh_now(cid: str, what: str = "followups") -> bool:
    """Run the follow-up engine for one company now (in this thread). True when it ran cleanly."""
    with results_lock(cid):
        t0 = time.time()
        p = workspace.run_script(["scripts/followup_engine.py", cid], timeout=180)
        ok = p.returncode == 0
        if not ok:
            log.warning("follow-up engine failed for a company (exit %s): %s", p.returncode, (p.stderr or "")[-300:])
        else:
            log.info("follow-ups refreshed in %.1fs", time.time() - t0)
    changed(cid, what)
    return ok


def refresh(cid: str, what: str = "followups") -> None:
    """Queue a refresh (events that arrive together are folded into one run)."""
    if _pending.get(cid):
        return
    _pending[cid] = True

    def job():
        _pending[cid] = False
        refresh_now(cid, what)
    _pool.submit(job)
