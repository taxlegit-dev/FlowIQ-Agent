# FlowIQ-Agent — Codebase Overview

A short map of the repository (239 tracked files, about 32.5k lines). Nothing here changes the code.

## What it is
FlowIQ automates finance controls on **TallyPrime**: it finds overdue receivables, duplicate bills, GST ITC gaps, PO/GRN/bill mismatches and similar problems. **Scripts detect**, **Claude judges** each finding, and **a person approves** before anything is sent or written back to Tally. Business data stays on the client PC. Each run goes to the engine as an encrypted bundle and is wiped after processing.

```
Browser → web (Next.js, Vercel) → Postgres (accounts/config/run metadata only)
              │  ▲ agent polls                │ presigned URLs
              ▼  │                            ▼
         engine (Python/FastAPI) ◄──── S3 bucket ◄──── Desktop Agent (Windows) → TallyPrime
              │                                            │
              ▼                                            ▼
         Claude API (judgement only)            Local encrypted store (all data)
```

## Top-level layout
| Path | Purpose |
| --- | --- |
| `web/` | Next.js 15 + TypeScript web app and backend APIs, Postgres, S3 |
| `engine/` | Python processing engine: runs legacy use-case scripts plus the Claude judgement layer |
| `agent/` | Windows desktop agent: Tally connection, sync, local storage, job runner |
| `docs/` | Architecture, Claude tasks, deploy, security and Tally connection guides |
| `.github/workflows/ci.yml` | CI: lint, typecheck, test and build for web; pytest for engine and agent |
| `docker-compose.yml` | Local MinIO (S3 stand-in) on ports 9100 and 9001 |
| `test_advance.mjs` | Ad-hoc debug script that queries one job from a local Postgres |

## `web/` — frontend + backend
- **Pages** (`src/app/(app)`, `(auth)`): dashboard, company detail, connections, device pairing, settings, login and signup. `actions.ts` holds the server actions.
- **API routes** (`src/app/api`):
  - `agent/*`: pairing, heartbeat, job claim and events, relay, evidence and change notices.
  - `cron/schedule` (every 15 min) and `cron/advance` (every 5 min), set in `vercel.json`.
  - `companies/[id]/live`: live data relayed from the agent.
  - `webhooks/brevo-*`: email delivery events and inbound replies.
  - `health`.
- **Components** (`src/components`): company hub, impact and overview views, rules tab, settings, app shell.
- **Lib** (`src/lib`): auth and session (scrypt, HS256 JWT), agent auth, DB, jobs, relay, engine client (HMAC), storage (S3), notify (Brevo/SmartPing), audit, crypto, env, and the use-case catalogue.
- **DB** (`db/schema.sql`): 13 tables. They are tenants, users, agents, agent_pairings, companies, company_usecases, sources, jobs, relay_requests, reply_routes, deliveries, audit_events and rate_limits.
- **Scripts**: `migrate`, `reset`, `init-storage`. **Tests**: `tests/lib.test.ts` (Vitest, about 10 cases).

## `engine/` — processing
- `api/index.py`: FastAPI app with 5 routes: `/healthz`, `/v1/run`, `/v1/ai/reply`, `/v1/ai/map-columns` and `/v1/rules`. Every call except `/healthz` is HMAC-signed. It deploys to Vercel with a 300 s, 3 GB function.
- `flowiq_engine/`:
  - `runner.py`: the job pipeline. It decrypts the bundle, runs the steps in a temporary folder, encrypts the results and wipes the folder.
  - `crypto.py`: AES-256-GCM envelope.
  - `bundle.py`: safe tar extraction.
  - `security.py`: HMAC signing.
  - `settings.py`: environment config.
  - `rules.py` / `rules_helper.py`: per-company rules service.
- `flowiq_engine/ai/`:
  - `client.py`: Claude calls through a schema-validated `submit` tool with prompt caching, retrying once on an invalid answer.
  - `tasks.py`, `schemas.py` (Pydantic) and 6 prompts: finding review, penalty ledgers, applicability, reply classification, column mapping and document classification.
  - Model routing: Opus for finding review, Sonnet for documents and applicability, Haiku for light tasks.
- `legacy/`: the original Cowork automation, copied unchanged.
  - `scripts/`: about 45 scripts covering the Tally connector and mirror, normalize, run_usecases, action_engine, follow-ups, MIS, CFO reports, GST-2B recon, Amazon recon, WhatsApp sending and Tally write-back.
  - `scripts/usecases/`: about 45 `ucNN_*.py` modules (UC6 to UC54). They cover GST ITC, 3-way match, TDS, MSME payments, bank recon, inventory, fixed assets, journal review, cash forecast, Amazon marketplace and more.
  - `config/*.yaml|json`: rules, playbooks, use-case catalogue and requirements, message templates, WhatsApp and Tally-write config.
  - `RULES_INPUT.xlsx`: default rules sheet.
- **Tests**: `test_engine.py` (24) and `test_model_routing.py` (2).

## `agent/` — Windows desktop agent
- `service.py`: background loop with a heartbeat every 60 s, job polls every 15 s and relay polls every 3 s. It only makes outbound HTTPS calls.
- `api.py`: backend client.
- `jobs.py`: job execution (sync Tally, then pack, encrypt and upload, then download and store results).
- `relay.py`: answers web-app requests from local files, such as findings, approvals and `rules_get`/`rules_put`.
- `tally.py`: local and server Tally modes, plus a staged `probe()` diagnostic covering DNS, the public-IP guard, TCP, the Tally service and companies.
- `secure_store.py`: DPAPI-protected encrypted settings.
- `setup_ui.py` + `setup_page.html`: local setup page on `127.0.0.1:47321`, with a token, Host/Origin checks and a CSP.
- `sources.py` (folder sources), `company_rules.py`, `workspace.py`, `paths.py`, `local.py`, `bundle.py`.
- `packaging/`: Windows build, install and uninstall PowerShell scripts. `tools/vendor_legacy.py` copies only the connector and storage scripts into the agent.
- **Tests**: `test_agent.py` (25).

## A daily run (end-to-end)
1. Cron queues the job for the company.
2. The agent claims it, syncs Tally, encrypts the company folder and uploads it.
3. The backend calls the engine.
4. The engine runs penalty-ledger classification, the use cases, evidence indexing, **Claude finding review (mandatory)**, then builds actions, MIS and reports, and returns encrypted results.
5. The agent stores the results locally, and the backend deletes the transfer objects.
6. Approvals in the web app send messages through Brevo (email) or SmartPing (WhatsApp), or queue Tally write-backs on the PC.

## Strengths
- Clean split: data on the PC, logic and IP in the engine, no business data in the central database.
- Strong security posture, documented in `docs/SECURITY.md`. It covers per-job encryption, HMAC with a replay window, safe extraction, DPAPI, pairing tokens stored as hashes, and roles.
- The legacy automation is reused unchanged, so behaviour stays the same as the Cowork version.
- CI covers all three parts.

## Observations / things to watch
- **`test_advance.mjs`** at the repo root hardcodes a local Postgres password and a job ID. It looks like a debug leftover, so remove it or move it out of version control.
- `docker-compose.yml` uses the default `minioadmin` credentials. That is fine for local development only.
- `engine/legacy/` is large (about 20k lines) and kept unchanged on purpose, so changes there need care because the agent uses some of the same scripts.
- Test coverage is light relative to the size of the codebase. There are about 60 tests in total, and the legacy use-case scripts have no direct tests.
- The README lists these as planned:
  - Gmail, Drive and M365 connectors
  - wiring column mapping into the source setup screens
  - password reset
  - billing
  - the "Ask FlowIQ" assistant
  - batch reviews
  - validation on the golden datasets (Vardhan, Kaveri, Aanya) before switching any client
