"""FlowIQ Desktop Agent.

  python -m flowiq_agent run              background agent + local setup page (Task Scheduler starts this at logon)
  python -m flowiq_agent setup            open the setup page of the running agent (or start one)
  python -m flowiq_agent detect           test local TallyPrime (localhost:9000)
  python -m flowiq_agent test --host H [--port 9000] [--allow-public]   test a Tally server
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import urllib.request
from logging.handlers import RotatingFileHandler

from . import paths, tally


def _logging() -> None:
    paths.ensure()
    h = RotatingFileHandler(paths.LOG_DIR / "agent.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[h, logging.StreamHandler()], format="%(asctime)s %(levelname)s %(name)s %(message)s")


def _single_instance():
    """Exclusive lock so two agents never sync the same company at once."""
    f = open(paths.HOME / "agent.lock", "a+")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return None
    return f


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="flowiq-agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("setup")
    d = sub.add_parser("detect")
    d.add_argument("--port", default=tally.DEFAULT_PORT)
    t = sub.add_parser("test")
    t.add_argument("--host", required=True)
    t.add_argument("--port", default=tally.DEFAULT_PORT)
    t.add_argument("--allow-public", action="store_true")
    a = ap.parse_args(argv)
    _logging()

    if a.cmd in ("detect", "test"):
        try:
            res = tally.detect_local(tally.validate_port(a.port)) if a.cmd == "detect" else tally.probe(
                tally.endpoint("server", a.host, a.port, a.allow_public))
        except tally.TallyConfigError as e:
            print(json.dumps({"ok": False, "code": e.code, "message": str(e)}, indent=1))
            return 2
        print(json.dumps(res.to_dict(), indent=1, ensure_ascii=False))
        return 0 if res.ok else 1

    from . import setup_ui
    if a.cmd == "setup":
        try:                                       # a running agent owns the setup page: just open it
            urllib.request.urlopen(f"http://127.0.0.1:{setup_ui.PORT}/", timeout=2)
            print(f"FlowIQ agent is running. Open the setup link from its tray / log: {paths.LOG_DIR / 'setup_url.txt'}")
            import webbrowser
            webbrowser.open((paths.LOG_DIR / "setup_url.txt").read_text().strip())
            return 0
        except Exception:
            pass
    lock = _single_instance()
    if lock is None:
        print("Another FlowIQ agent is already running on this account.")
        return 1
    from .service import Agent
import utils.transport
import utils.session
    agent = Agent()
    srv = setup_ui.serve(agent, open_browser=a.cmd == "setup")
    url_file = paths.LOG_DIR / "setup_url.txt"
    url_file.write_text(srv.setup_url)
    if os.name != "nt":
        os.chmod(url_file, 0o600)
    agent.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
