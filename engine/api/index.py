"""FlowIQ engine HTTP API (Vercel Python function or any ASGI host). Every call is HMAC-signed by the FlowIQ backend."""
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from pydantic import BaseModel, Field, ValidationError  # noqa: E402

from flowiq_engine import __version__  # noqa: E402
from flowiq_engine.ai.client import AIError, Claude  # noqa: E402
from flowiq_engine.ai.tasks import classify_reply, map_columns  # noqa: E402
from flowiq_engine.rules import RulesError, RulesRequest  # noqa: E402
from flowiq_engine.rules import run as run_rules  # noqa: E402
from flowiq_engine.runner import JobError, JobRequest, run_job  # noqa: E402
from flowiq_engine.security import AuthError, verify  # noqa: E402
from flowiq_engine.settings import SETTINGS  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
app = FastAPI(title="FlowIQ engine", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)


async def _body(request: Request, model: type[BaseModel]):
    raw = await request.body()
    if len(raw) > 1_000_000:
        raise HTTPException(413, "request too large")
    try:
        verify(SETTINGS.shared_secret, request.headers.get("x-flowiq-timestamp"), request.headers.get("x-flowiq-signature"), raw)
    except AuthError as e:
        raise HTTPException(401, str(e)) from None
    try:
        return model.model_validate(json.loads(raw))
    except (ValueError, ValidationError) as e:
        raise HTTPException(422, f"invalid request: {str(e)[:300]}") from None


class ReplyReq(BaseModel):
    email: dict
    context: dict | None = None


class MapReq(BaseModel):
    target: dict
    headers: list[str] = Field(max_length=200)
    rows: list[list] = Field(default_factory=list, max_length=5)


@app.get("/healthz")
def healthz():
    return {"ok": True, "version": __version__, "ai_configured": bool(SETTINGS.anthropic_key)}


@app.post("/v1/run")
async def run(request: Request):
    req = await _body(request, JobRequest)
    try:
        return run_job(req)                     # sync work in a threadpool-free function: one job per invocation
    except JobError as e:
        raise HTTPException(422, str(e)) from None
    except AIError as e:
        raise HTTPException(503, f"AI service unavailable: {str(e)[:200]}") from None
    except Exception as e:                      # never echo data; the type is enough to debug from logs
        logging.exception("job %s failed", req.job_id)
        raise HTTPException(500, f"engine error ({type(e).__name__})") from None


@app.post("/v1/ai/reply")
async def reply(request: Request):
    req = await _body(request, ReplyReq)
    try:
        return classify_reply(Claude(SETTINGS.anthropic_key), req.email, req.context).model_dump()
    except AIError as e:
        raise HTTPException(503, str(e)[:200]) from None


@app.post("/v1/ai/map-columns")
async def map_cols(request: Request):
    req = await _body(request, MapReq)
    try:
        return map_columns(Claude(SETTINGS.anthropic_key), req.target, req.headers, req.rows).model_dump()
    except AIError as e:
        raise HTTPException(503, str(e)[:200]) from None


@app.post("/v1/rules")
async def company_rules(request: Request):
    """Company rules: view (rows + profile suggestions), apply (validated new rules file) or export (Excel sheet)."""
    req = await _body(request, RulesRequest)
    try:
        return run_rules(req)
    except RulesError as e:
        raise HTTPException(422, str(e)) from None
