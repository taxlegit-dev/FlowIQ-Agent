"""Copy the agent's share of the existing FlowIQ scripts (Tally connector + storage only) into flowiq_agent/legacy/.
Run before packaging: python tools/vendor_legacy.py"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from flowiq_agent.workspace import subset  # noqa: E402

src, dest = ROOT.parent / "engine" / "legacy", ROOT / "flowiq_agent" / "legacy"
shutil.rmtree(dest, ignore_errors=True)
subset(src, dest)
print(f"vendored connector scripts into {dest}")
