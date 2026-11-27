"""The agent's local install tree (same layout as Documents\\FlowIQ\\Automation) and the connector scripts it runs.

Only the Tally connector, storage and the follow-up engine are installed on the PC. Use-case logic, prompts and the use-case
rules stay on the FlowIQ server; the agent gets a rules file with the global settings and the follow-up rules only. The
follow-up engine (timing, tone, copies and escalation from the follow-up rules; wording from message_templates.yaml) runs
here so a send, a reply or a delivery event shows its next step within seconds.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from . import paths

AGENT_SCRIPTS = ("common.py", "tally_connector.py", "tally_mirror.py", "mirror_stage.py", "tally_capabilities.py",
                 "detect_changes.py", "storage.py", "normalize.py", "tally_write.py", "daily_run.py", "whatsapp_send.py",
                 "followup_engine.py")
AGENT_CONFIG = ("settings.yaml", "data_requirements.yaml", "tally_write.json", "message_templates.yaml")


def subset(src: Path, dest: Path) -> None:
    """Copy the agent's share of the legacy package to dest (used by install and by tools/vendor_legacy.py)."""
    (dest / "scripts").mkdir(parents=True, exist_ok=True)
    (dest / "config").mkdir(parents=True, exist_ok=True)
    for f in AGENT_SCRIPTS:
        shutil.copy2(src / "scripts" / f, dest / "scripts" / f)
    for f in AGENT_CONFIG:
        shutil.copy2(src / "config" / f, dest / "config" / f)
    rules = yaml.safe_load((src / "config" / "rules.yaml").read_text(encoding="utf-8")) or {}
    (dest / "config" / "rules.yaml").write_text(yaml.safe_dump({"global": rules.get("global", {}), "followup": rules.get("followup", {}),
                                                                 "use_cases": {}}, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _fingerprint(src: Path) -> str:
    h = hashlib.sha256()
    for f in AGENT_SCRIPTS:
        h.update((src / "scripts" / f).read_bytes())
    for f in AGENT_CONFIG + ("rules.yaml",):
        h.update((src / "config" / f).read_bytes())
    return h.hexdigest()[:16]


def install() -> Path:
    """Install or upgrade the connector scripts. Company data and company config are never touched."""
    paths.ensure()
    src, ws = paths.legacy_source(), paths.WORKSPACE
    fp, marker = _fingerprint(src), ws / ".connector_version"
    if not marker.exists() or marker.read_text().strip() != fp:
        subset(src, ws)
        marker.write_text(fp)
    for d in ("companies", "logs", "inbox", "config/companies"):
        (ws / d).mkdir(parents=True, exist_ok=True)
    if not (ws / "config" / "companies.yaml").exists():
        write_companies([])
    return ws


def write_companies(selected: list[dict]) -> None:
    """config/companies.yaml in the existing format: one entry per company the user selected."""
    data = {"companies": [{"tally_name": c["tally_name"], "enabled": True, **({"from": c["from"]} if c.get("from") else {})} for c in selected]}
    p = paths.WORKSPACE / "config" / "companies.yaml"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    os.replace(tmp, p)


def set_tally_write(cid: str, enabled: bool) -> None:
    """Per-company switch for approved Tally entries (existing config/tally_write.json; off by default)."""
    p = paths.WORKSPACE / "config" / "tally_write.json"
    cfg = json.loads(p.read_text(encoding="utf-8"))
    cos = set(cfg.get("enabled_companies", []))
    cos = cos | {cid} if enabled else cos - {cid}
    cfg["enabled_companies"] = sorted(cos)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def tally_write_enabled() -> list[str]:
    try:
        return json.loads((paths.WORKSPACE / "config" / "tally_write.json").read_text(encoding="utf-8")).get("enabled_companies", [])
    except (OSError, ValueError):
        return []


def legacy_module(name: str):
    install()
    sp = str(paths.WORKSPACE / "scripts")
    if sp not in sys.path:
        sys.path.insert(0, sp)
    return importlib.import_module(name)


def run_script(args: list[str], env_extra: dict[str, str] | None = None, timeout: int = 3600) -> subprocess.CompletedProcess:
    """Run one existing script in the workspace with the agent's own Python (the packaged runtime)."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", **(env_extra or {}))
    return subprocess.run([sys.executable, *args], cwd=paths.WORKSPACE, env=env, capture_output=True, text=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def company_dir(cid: str) -> Path:
    return paths.WORKSPACE / "companies" / cid
