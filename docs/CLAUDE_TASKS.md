# Claude API tasks in FlowIQ

Scripts **detect**, Claude **judges with reasons**, a person **approves**. Claude never calculates amounts, never sends
anything and never writes to Tally. Every task has a prompt file, a fixed output schema (validated with Pydantic before use)
and a deterministic policy applied after it. All calls go through `engine/flowiq_engine/ai/client.py`:

- the prompt is the cached system prompt (prompt caching), the input is JSON in the user turn;
- the answer is accepted only through a `submit` tool whose schema is the task's output model; an invalid answer is sent
  back once with the validation errors, a second failure raises `AIError` (the item stays held, never guessed);
- optional read-only investigation tools run against the job's own temporary data (one company only);
- outputs shown to clients must not mention Claude/Anthropic (enforced in the schema); they appear as "FlowIQ Review".

**Models by task** (cost-optimised; each can be overridden by its environment variable): finding review → Opus
(`FLOWIQ_MODEL_REVIEW`, never downgraded); document reading and use-case applicability → Sonnet (`FLOWIQ_MODEL_DOCUMENTS`);
reply reading, penalty ledgers and column mapping → Haiku (`FLOWIQ_MODEL_LIGHT`; the old `FLOWIQ_MODEL_CLASSIFY` is still
read as a fallback). Every model goes through the same validated `submit` step and the same post-checks, so outputs keep one
shape whichever model answers.

| # | Task | When | Model (env) | Input | Output (schema) | Policy after Claude | Prompt |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | **Finding review** (mandatory gate, replaces Cowork step 4R) | Every run, for every new or materially changed finding (amount moved > 25 %, different rule) | `FLOWIQ_MODEL_REVIEW` (default `claude-opus-5-5`) | Findings grouped by party (≤ 6), each with vouchers, narrations, party details, rule and evidence; tools: `get_vouchers`, `get_party_findings`, `get_party_documents`, `get_party_replies` | `ReviewOut`: per finding `keep`/`drop`, specific reason (12-400 chars), confidence, evidence used, optional rule suggestion | A drop with confidence < tenant minimum (default 0.70) or amount ≥ tenant threshold (default ₹1,00,000) is **held for the owner** ("Needs your look"). Ids not returned stay pending (held back). Kept findings become actions; dropped ones are listed with reasons. Recorded with the existing `finding_review.py record` (reviewer "FlowIQ Review") | `prompts/finding_review.md` |
| 2 | **Penalty / late-fee ledger classification** (replaces step 3c) | Each run, only ledgers not yet reviewed | `FLOWIQ_MODEL_LIGHT` (default `claude-haiku-5-5`) | New ledgers with parent and group, current selection | `PenaltyOut`: full selected list, unclear names, notes | Only names that exist in the company's Tally data are kept; saved with `rules_sheet.py penalty-save` | `prompts/penalty_ledgers.md` |
| 3 | **Applicability review** | First run of a company, and on "Re-check applicability" | `FLOWIQ_MODEL_DOCUMENTS` (default `claude-sonnet-5-5`) | Output of `company_profile.py run` (measured counts and proposed outcome per use case) | `ApplicabilityOut`: per use case agree / concern / plain-English explanation, summary | Shown to the owner; never applied automatically. `applicable_data_missing` can never become `not_applicable` | `prompts/applicability.md` |
| 4 | **Reply classification** (replaces step 3) | A reply arrives at the Brevo inbound address of an approved email | `FLOWIQ_MODEL_LIGHT` (default `claude-haiku-5-5`) | Email (from, subject, date, body), finding reference | `ReplyOut`: promise_to_pay / dispute / remittance / pod / other, summary, promised amount and date, confidence | Recorded by the agent in `evidence/replies.csv`; the existing action engine then routes disputes, cites promises, or asks to book receipts | `prompts/reply_classification.md` |
| 5 | **Column mapping** | Engine endpoint `/v1/ai/map-columns`, ready; not yet called from the source setup screens (next step, see README "Not yet included") | `FLOWIQ_MODEL_LIGHT` (default `claude-haiku-5-5`) | Target fields, headers, ≤ 5 sample rows | `MappingOut`: field → header (or null), confidence, missing required fields | Headers not in the file are discarded; the owner confirms the mapping once; later files use it without Claude | `prompts/column_mapping.md` |

**Filtering irrelevant findings and actions** happens at three points: applicability (task 3, owner-confirmed, switches a
use case off with a reason), activation (only active use cases run), and the finding review (task 1, drops false positives,
resolved items and immaterial items with reasons). An action exists only for a kept finding.

**Accuracy safeguards**: Pydantic-validated outputs, ids cross-checked, review deadlines that leave items held (never
auto-kept), tenant-tunable gate, owner overrides recorded and applied at the next run, prompt files versioned in git.
Before switching a client from Cowork, run the golden datasets (Vardhan, Kaveri, Aanya) and compare keep/drop decisions and
planted exceptions with the Cowork results (see `docs/DEPLOY.md`, "Validate").

**Data sent to Claude**: only the context of the item being judged (finding, its vouchers, party details, document
excerpts), from the engine, under a zero-data-retention arrangement with Anthropic (request it before go-live). The Fable /
Mythos models need 30-day retention and are not used.
