"""Where the agent keeps things. Everything lives under one folder on the user's system (FLOWIQ_AGENT_HOME)."""
import os
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parent


def _default_home() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "FlowIQ" / "Agent"
    return Path.home() / ".flowiq-agent"


HOME = Path(os.environ.get("FLOWIQ_AGENT_HOME") or _default_home())
WORKSPACE = HOME / "automation"          # same layout as Documents\FlowIQ\Automation: scripts/, config/, companies/<id>/ ...
SECURE_FILE = HOME / "agent.secure"      # encrypted settings: server token, Tally connection, folder sources
LOG_DIR = HOME / "logs"


def legacy_source() -> Path:
    """Vendored connector scripts (built by tools/vendor_legacy.py); in a source checkout, fall back to the engine copy."""
    vendored = PKG / "legacy"
    if (vendored / "scripts" / "tally_connector.py").exists():
        return vendored
    dev = PKG.parent.parent / "engine" / "legacy"
    if dev.exists():
        return dev
    sys.exit("FlowIQ agent is incomplete: connector scripts are missing (run tools/vendor_legacy.py)")


def ensure() -> None:
    for d in (HOME, WORKSPACE, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
