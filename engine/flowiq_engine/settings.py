"""Engine configuration, read once from the environment. Nothing here is a secret default."""
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEGACY = ROOT / "legacy"


def _load_dotenv() -> None:
    """Auto-load .env or .env.local from engine, web, or workspace root for local dev."""
    candidates = [
        ROOT / ".env",
        ROOT / ".env.local",
        ROOT.parent / "web" / ".env.local",
        ROOT.parent / "web" / ".env",
        ROOT.parent / ".env.local",
        ROOT.parent / ".env",
    ]
    for p in candidates:
        if p.is_file():
            try:
                for line in p.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    line = line.split(" #", 1)[0].split(" //", 1)[0].strip()
                    k, _, v = line.partition("=")
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k and k not in os.environ:
                        os.environ[k] = v
            except OSError:
                pass


_load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _default_work_dir() -> str:
    if os.environ.get("FLOWIQ_WORK_DIR"):
        return os.environ["FLOWIQ_WORK_DIR"]
    if os.path.isdir("/tmp"):
        return "/tmp"
    return tempfile.gettempdir()


@dataclass(frozen=True)
class Settings:
    shared_secret: str = os.environ.get("ENGINE_SHARED_SECRET", "")
    anthropic_key: str = os.environ.get("ANTHROPIC_API_KEY", "")
    # One model per kind of work (each can be overridden by its env var):
    #   review     - review of financial findings (Opus; never downgrade)
    #   documents  - document reading and use-case applicability (Sonnet)
    #   light      - reply reading, penalty ledgers, column mapping (Haiku)
    model_review: str = os.environ.get("FLOWIQ_MODEL_REVIEW", "claude-opus-5-5")
    model_documents: str = os.environ.get("FLOWIQ_MODEL_DOCUMENTS", "claude-sonnet-5-5")
    model_light: str = os.environ.get("FLOWIQ_MODEL_LIGHT", os.environ.get("FLOWIQ_MODEL_CLASSIFY", "claude-haiku-5-5"))
    work_dir: str = _default_work_dir()
    max_bundle_mb: int = _int("FLOWIQ_MAX_BUNDLE_MB", 250)
    job_budget_s: int = _int("FLOWIQ_JOB_BUDGET_SECONDS", 270)   # stay under the function's maxDuration
    step_timeout_s: int = _int("FLOWIQ_STEP_TIMEOUT_SECONDS", 180)
    review_concurrency: int = _int("FLOWIQ_REVIEW_CONCURRENCY", 6)
    # API-credit limits for the finding review (each finding reviewed is a paid Claude conversation):
    review_max_per_run: int = _int("FLOWIQ_REVIEW_MAX_PER_RUN", 60)       # largest first; the rest wait for the next run
    review_max_turns: int = _int("FLOWIQ_REVIEW_MAX_TURNS", 4)            # tool rounds per review conversation
    tool_result_max_chars: int = _int("FLOWIQ_TOOL_RESULT_MAX_CHARS", 6000)  # one tool answer sent back to Claude


SETTINGS = Settings()
