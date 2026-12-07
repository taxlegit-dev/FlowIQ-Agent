"""One way to call Claude for every FlowIQ judgement: a short tool loop that must end with a validated `submit` call.

- The task prompt is the cached system prompt; the input is JSON in the user turn.
- Optional investigation tools run locally against the job's data (never across companies).
- The answer is accepted only through the `submit` tool and only if it validates against the task's Pydantic model.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from ..settings import SETTINGS

log = logging.getLogger("flowiq.ai")
PROMPTS = Path(__file__).parent / "prompts"
T = TypeVar("T", bound=BaseModel)
Tool = tuple[str, dict, Callable[[dict], Any]]          # (description, input schema, handler)
MAX_TOOL_RESULT = SETTINGS.tool_result_max_chars     # every tool answer is re-sent on each later turn: keep it short


class AIError(Exception):
    pass


def prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def _blocks(content) -> list[dict]:
    out = []
    for b in content:
        if b.type == "text":
            out.append({"type": "text", "text": b.text})
        elif b.type == "tool_use":
            out.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
    return out


class Claude:
    def __init__(self, api_key: str, client=None):
        if client is None:
            if not api_key:
                raise AIError("ANTHROPIC_API_KEY is not set")
            import anthropic
            client = anthropic.Anthropic(api_key=api_key, max_retries=4, timeout=120)
        self.client = client

    def run(self, task: str, payload: dict, out: type[T], model: str, tools: dict[str, Tool] | None = None,
            max_turns: int = 8, max_tokens: int = 4096) -> T:
        tools = tools or {}
        defs = [{"name": n, "description": d, "input_schema": s} for n, (d, s, _) in tools.items()]
        defs.append({"name": "submit", "description": "Submit the final answer. Call exactly once, at the end.",
                     "input_schema": out.model_json_schema()})
        system = [{"type": "text", "text": prompt(task), "cache_control": {"type": "ephemeral"}}]
        messages: list[dict] = [{"role": "user", "content": "Input (JSON):\n" + json.dumps(payload, ensure_ascii=False, default=str)}]
        fixes = 0
        for turn in range(max_turns):
            force = turn == max_turns - 1 or not tools
            tool_choice = {"type": "tool", "name": "submit"} if force else {"type": "auto"}
            try:
                resp = self.client.messages.create(
                    model=model, max_tokens=max_tokens, system=system, tools=defs, messages=messages,
                    tool_choice=tool_choice)
            except Exception as e:
                if "tool_choice" in str(e) and force:
                    try:
                        resp = self.client.messages.create(
                            model=model, max_tokens=max_tokens, system=system, tools=defs, messages=messages,
                            tool_choice={"type": "auto"})
                    except Exception as e2:
                        raise AIError(str(e2)) from e2
                else:
                    raise AIError(str(e)) from e
            content = _blocks(resp.content)
            messages.append({"role": "assistant", "content": content})
            uses = [b for b in content if b["type"] == "tool_use"]
            if not uses:
                messages.append({"role": "user", "content": "Finish now by calling the submit tool."})
                continue
            results = []
            for u in uses:
                if u["name"] == "submit":
                    try:
                        return out.model_validate(u["input"])
                    except ValidationError as e:
                        fixes += 1
                        if fixes > 2:
                            raise AIError(f"{task}: output failed validation twice: {e.errors()[:3]}") from e
                        results.append({"type": "tool_result", "tool_use_id": u["id"], "is_error": True,
                                        "content": "Invalid submission, fix and call submit again: " + str(e.errors()[:5])})
                    continue
                handler = tools.get(u["name"])
                try:
                    res = handler[2](u["input"]) if handler else {"error": f"unknown tool {u['name']}"}
                    text = json.dumps(res, ensure_ascii=False, default=str)[:MAX_TOOL_RESULT]
                    results.append({"type": "tool_result", "tool_use_id": u["id"], "content": text})
                except Exception as e:                      # a tool failure is reported to the model, never fatal
                    log.warning("%s tool %s failed: %s", task, u["name"], type(e).__name__)
                    results.append({"type": "tool_result", "tool_use_id": u["id"], "is_error": True, "content": f"tool failed: {type(e).__name__}"})
            messages.append({"role": "user", "content": results})
        raise AIError(f"{task}: no valid submission after {max_turns} turns")
