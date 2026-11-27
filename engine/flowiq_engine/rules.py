"""Company rules service for the web app's Rules page. Stateless: every call builds a temporary copy of the legacy package
with this company's own rules file (sent by the web app, read from the PC by the agent), runs rules_helper.py in it and wipes
the copy. Nothing is stored; the new rules file goes back to the PC through the agent."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from .settings import LEGACY

log = logging.getLogger("flowiq.rules")
HELPER = Path(__file__).with_name("rules_helper.py")
MAX_RULES_BYTES = 256 * 1024


class RulesError(Exception):
    """Message is shown to the owner."""


class Change(BaseModel):
    path: str = Field(min_length=3, max_length=200, pattern=r"^[A-Za-z0-9_.]+$")
    value: str | int | float | bool | list | dict | None = None
    raw: bool = True                 # True: typed by the owner (validated / parsed); False: a profile suggestion as measured
    reset: bool = False              # back to the global default


class RulesRequest(BaseModel):
    cmd: Literal["view", "apply", "export"]
    company_key: str = Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")
    rules_yaml: str = Field(default="", max_length=MAX_RULES_BYTES)
    profile: dict | None = None
    changes: list[Change] = Field(default_factory=list, max_length=500)


def run(req: RulesRequest) -> dict:
    try:
        company = yaml.safe_load(req.rules_yaml) if req.rules_yaml.strip() else {}
    except yaml.YAMLError:
        raise RulesError("This company's rules file on the PC is not valid; it was not changed.") from None
    if company is not None and not isinstance(company, dict):
        raise RulesError("This company's rules file on the PC is not valid; it was not changed.")
    with tempfile.TemporaryDirectory(prefix="fiq_rules_") as tmp:
        tree = Path(tmp)
        shutil.copytree(LEGACY / "scripts", tree / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(LEGACY / "config", tree / "config", ignore=shutil.ignore_patterns("companies"))
        (tree / "companies").mkdir()
        cdir = tree / "config" / "companies" / req.company_key
        cdir.mkdir(parents=True)
        if company:
            (cdir / "rules.yaml").write_text(yaml.safe_dump(company, allow_unicode=True, sort_keys=False), encoding="utf-8")
        shutil.copy2(HELPER, tree / "scripts" / "_rules_helper.py")
        payload = {"cmd": req.cmd, "cid": req.company_key, "profile": req.profile,
                   "changes": [c.model_dump() for c in req.changes]}
        env = dict(
            os.environ,
            HOME=str(tree),
            PYTHONIOENCODING="utf-8",
        )
        try:
            p = subprocess.run([sys.executable, "scripts/_rules_helper.py"], cwd=tree, env=env, input=json.dumps(payload, default=str),
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        except subprocess.TimeoutExpired:
            raise RulesError("Reading the rules took too long; try again.") from None
        if p.returncode != 0:
            log.warning("rules helper failed (code %s): stderr=%s stdout=%s", p.returncode, p.stderr.strip(), p.stdout.strip())
            raise RulesError("The rules could not be read (engine error).")
        try:
            out = json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RulesError("The rules could not be read (engine error).") from None
    if "error" in out:
        raise RulesError(out["error"])
    return out
