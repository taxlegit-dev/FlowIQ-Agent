"""The Claude judgement tasks of FlowIQ. Each task: input contract -> Claude (prompt in prompts/<task>.md) -> validated
output -> deterministic policy. Scripts detect; Claude judges with reasons; the owner approves."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from ..settings import SETTINGS
from .client import AIError, Claude, log
from .schemas import ApplicabilityOut, DocumentClass, MappingOut, PenaltyOut, ReplyOut, ReviewOut

TEXT_EXT = {".txt", ".eml", ".md", ".csv", ".html", ".htm", ".json"}
GROUP_SIZE = 6


def _csv(p: Path) -> pd.DataFrame:
    if not p.exists() or p.stat().st_size == 0:
        return pd.DataFrame()
    try:
        return pd.read_csv(p, dtype=str, keep_default_na=False)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


class CompanyView:
    """Read-only access to one company's data inside the job tree: the review tools' only data source."""

    def __init__(self, tree: Path, cid: str):
        self.base = tree / "companies" / cid
        self._v: pd.DataFrame | None = None

    @property
    def vouchers(self) -> pd.DataFrame:
        if self._v is None:
            parts = [_csv(p) for p in sorted((self.base / "data" / "transactions").glob("*/*/vouchers.csv"))]
            self._v = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
        return self._v

    def get_vouchers(self, refs: list[str]) -> list[dict]:
        v, refs = self.vouchers, {str(r).strip() for r in refs if str(r).strip()}
        if v.empty or not refs:
            return []
        m = pd.Series(False, index=v.index)
        for col in ("VOUCHERNUMBER", "REFERENCE", "voucher_key"):
            if col in v:
                m |= v[col].isin(refs)
        cols = [c for c in ("txn_date", "VOUCHERTYPENAME", "VOUCHERNUMBER", "REFERENCE", "PARTYLEDGERNAME", "total_debit",
                            "NARRATION", "ISCANCELLED", "ISOPTIONAL") if c in v]
        return v.loc[m, cols].head(30).to_dict("records")

    def party_findings(self, party: str) -> list[dict]:
        f = _csv(self.base / "findings" / "findings_latest.csv")
        if f.empty or "party" not in f:
            return []
        cols = [c for c in ("finding_id", "use_case", "title", "amount_at_stake", "rule_id_triggered", "voucher_refs") if c in f]
        return f.loc[f["party"] == party, cols].head(40).to_dict("records")

    def party_documents(self, party: str) -> list[dict]:
        idx = _csv(self.base / "evidence" / "evidence_index.csv")
        if idx.empty or "party" not in idx:
            return []
        out = []
        for r in idx[idx["party"] == party].head(15).to_dict("records"):
            r["excerpt"] = self._excerpt(r.get("file", ""))
            out.append({k: r.get(k, "") for k in ("type", "file", "refs", "status", "excerpt")})
        return out

    def party_replies(self, party: str) -> list[dict]:
        r = _csv(self.base / "evidence" / "replies.csv")
        return r[r["party"] == party].tail(10).to_dict("records") if not r.empty and "party" in r else []

    def _excerpt(self, rel: str, n: int = 1500) -> str:
        if not rel:
            return ""
        root = self.base.parent.parent.resolve()
        for cand in (root / rel, self.base / "evidence" / rel):
            p = cand.resolve()
            if str(p).startswith(str(root)) and p.is_file() and p.suffix.lower() in TEXT_EXT:
                return p.read_text(encoding="utf-8", errors="ignore")[:n]
        return ""

    def tools(self) -> dict:
        s = lambda **props: {"type": "object", "properties": props, "required": list(props)}
        return {
            "get_vouchers": ("Full detail of vouchers by voucher number, supplier reference or voucher key (max 30).",
                             s(refs={"type": "array", "items": {"type": "string"}, "maxItems": 30}),
                             lambda a: self.get_vouchers(a.get("refs", []))),
            "get_party_findings": ("All current findings for one party of this company.", s(party={"type": "string"}),
                                   lambda a: self.party_findings(a.get("party", ""))),
            "get_party_documents": ("Evidence files indexed for one party, with short text extracts.", s(party={"type": "string"}),
                                    lambda a: self.party_documents(a.get("party", ""))),
            "get_party_replies": ("Replies already recorded from one party.", s(party={"type": "string"}),
                                  lambda a: self.party_replies(a.get("party", ""))),
        }


@dataclass
class ReviewPolicy:
    min_confidence: float = 0.7          # a drop below this confidence is kept as a "Check first" action, not cleared
    drop_review_amount: float = 100000   # a drop at or above this amount (INR) goes to "Needs your look"


@dataclass
class ReviewResult:
    record: list[dict] = field(default_factory=list)       # decisions that pass the gate -> finding_review.record
    needs_owner: list[dict] = field(default_factory=list)  # no longer used: uncertain drops become "Check first" actions
    unreviewed: list[str] = field(default_factory=list)    # time ran out or the call failed: stay pending (held back)
    suggestions: list[dict] = field(default_factory=list)


def review_findings(claude: Claude, view: CompanyView, items: list[dict], policy: ReviewPolicy, deadline: float) -> ReviewResult:
    """Mandatory review of every pending finding, grouped by party so related findings are judged together.
    At most SETTINGS.review_max_per_run findings are reviewed per run (largest amount first); the rest stay pending and are
    reviewed on later runs, so one run's API spend is bounded."""
    amount = {it["finding_id"]: float(it.get("amount_at_stake") or 0) for it in items}
    cap = max(0, SETTINGS.review_max_per_run)
    ordered = sorted(items, key=lambda it: -amount.get(it["finding_id"], 0.0))
    items, later = ordered[:cap], ordered[cap:]
    groups: dict[str, list[dict]] = {}
    for it in items:
        groups.setdefault((it.get("party") or {}).get("name") or "_company", []).append(it)
    chunks = [g[i:i + GROUP_SIZE] for g in groups.values() for i in range(0, len(g), GROUP_SIZE)]
    res = ReviewResult()
    res.unreviewed += [it["finding_id"] for it in later]
    tools = view.tools()

    def one(chunk: list[dict]):
        ids = {c["finding_id"] for c in chunk}
        if time.time() > deadline:
            return ids, None
        try:
            out = claude.run("finding_review", {"findings": chunk}, ReviewOut, SETTINGS.model_review, tools=tools,
                             max_turns=SETTINGS.review_max_turns)
            return ids, out
        except AIError as e:
            log.warning("review chunk failed: %s", e)
            return ids, None

    with ThreadPoolExecutor(max_workers=max(1, SETTINGS.review_concurrency)) as ex:
        for ids, out in ex.map(one, chunks):
            got = {d.finding_id: d for d in (out.decisions if out else []) if d.finding_id in ids}
            res.unreviewed += sorted(ids - set(got))
            for fid, d in got.items():
                row = {"finding_id": fid, "decision": d.decision, "reason": d.reason, "confidence": d.confidence,
                       "evidence_used": d.evidence_used}
                if d.rule_suggestion:
                    res.suggestions.append({"finding_id": fid, "suggestion": d.rule_suggestion})
                # No separate approval of findings: an uncertain or large drop is not silently cleared - it becomes an action
                # marked "Check first", with the review's doubt shown, and the owner sends it or dismisses it at the action stage.
                held = d.decision == "drop" and (d.confidence < policy.min_confidence or amount.get(fid, 0) >= policy.drop_review_amount)
                if held:
                    row = dict(row, decision="keep", check=True,
                               reason=f"Check first - FlowIQ's review thinks this may not be an issue ({round(d.confidence * 100)}% sure): {d.reason}")
                res.record.append(row)
    return res


def classify_penalty_ledgers(claude: Claude, candidates: dict) -> PenaltyOut:
    allowed = {x["ledger"] for x in candidates.get("new", [])} | set(candidates.get("current") or [])
    out = claude.run("penalty_ledgers", {"new_ledgers": candidates.get("new", []), "current": candidates.get("current") or []},
                     PenaltyOut, SETTINGS.model_light, max_tokens=2048)
    out.selected = sorted({n for n in out.selected if n in allowed})     # never a ledger that is not in the company's Tally
    out.unclear = [n for n in out.unclear if n in allowed]
    return out


def review_applicability(claude: Claude, profile: dict) -> ApplicabilityOut:
    return claude.run("applicability", {"profile": profile}, ApplicabilityOut, SETTINGS.model_documents, max_tokens=4096)


def classify_reply(claude: Claude, email: dict, context: dict | None) -> ReplyOut:
    return claude.run("reply_classification", {"email": email, "context": context or {}}, ReplyOut, SETTINGS.model_light, max_tokens=1024)


def map_columns(claude: Claude, target: dict, headers: list[str], rows: list[list]) -> MappingOut:
    out = claude.run("column_mapping", {"target": target, "headers": headers, "sample_rows": rows[:5]}, MappingOut,
                     SETTINGS.model_light, max_tokens=1024)
    hs = set(headers)
    for m in out.mapping:
        if m.header is not None and m.header not in hs:
            m.header, m.confidence = None, 0.0
    return out


def classify_document(claude: Claude, catalogue: dict, item: dict) -> DocumentClass:
    """One file from an owner's folder: its type (a catalogue key or unknown), how sure, period, parties and column mapping.
    Anything outside the catalogue, or a heading the file does not have, is removed before the answer is used."""
    out = claude.run("document_classification", {"catalogue": catalogue, "file": item}, DocumentClass, SETTINGS.model_documents,
                     max_tokens=2048)
    if out.type not in catalogue:
        out.type, out.confidence, out.mapping = "unknown", 0.0, []
    heads = {h for sh in item.get("sheets", []) for h in sh.get("headers", [])}
    fields = {f["name"] for f in (catalogue.get(out.type) or {}).get("fields", [])}
    out.mapping = [m for m in out.mapping if m.field in fields and m.header in heads]
    sheets = {sh.get("name") for sh in item.get("sheets", [])}
    if out.sheet not in sheets:
        out.sheet = None
    return out
