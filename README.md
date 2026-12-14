# FlowIQ platform

FlowIQ automates finance controls on TallyPrime: it finds overdue receivables, duplicate bills and payments, GST input-credit
gaps, PO/GRN/bill mismatches and more, has every finding reviewed before it can become an action, and sends nothing
until a person approves it. This repository moves the Claude Cowork automation to FlowIQ's own platform:

| Folder | What | Deploys to |
| --- | --- | --- |
| `web/` | FlowIQ web app and backend APIs (Next.js 15, TypeScript, Postgres) | Vercel project 1 |
| `engine/` | Processing engine: existing use-case scripts (`engine/legacy`, unchanged) + Claude judgement layer (Python, FastAPI) | Vercel project 2 (or a container) |
| `agent/` | FlowIQ Desktop Agent for Windows: TallyPrime connection (local / server), sync, local encrypted store | Signed installer on each client PC / Tally server |
| `docs/` | `ARCHITECTURE.md` (component roles), `CLAUDE_TASKS.md` (every Claude task, prompt, output, gate), `TALLY_CONNECTION.md`, `CONNECTORS.md` (Amazon, Flipkart, GST Portal), `DEPLOY.md`, `SECURITY.md` | — |

**Data rule:** Tally data, findings, actions, evidence and reports are stored only on the client's system. Each run sends
an encrypted bundle to the engine, which processes it in a temporary folder and returns encrypted results; FlowIQ's
database holds accounts, configuration and run counts only.

**Connectors:** Amazon Seller Central, Flipkart Seller Hub and the GST Portal (through a GST Suvidha Provider) are suggested
when the company's Tally data shows they would complete an analysis, and connected by the owner in the FlowIQ agent on the PC
(setup page > Connections: *Sign in with FlowIQ* or the company's own app keys). The sign-in is kept encrypted on that PC and the
data is fetched there like Tally; the server stores no sign-in and shows only each connection's status (`docs/CONNECTORS.md`).

**IP rule:** use-case scripts, rules, prompts and report builders live only in `engine/`. The agent contains only the
Tally connector and storage scripts.

## Quick start
See `docs/DEPLOY.md`. In short: create Postgres and an S3 transfer bucket → deploy `engine/` and `web/` as two Vercel
projects with the environment in `web/.env.example` → `npm run db:migrate` → build the agent with
`agent/packaging/build_windows.ps1` → install it on the Tally PC and pair it.

## Tests
```
cd web && npm ci && npm run lint && npm run typecheck && npm test && npm run build
cd engine && pip install -r requirements-dev.txt && pytest
cd agent && pip install -r requirements-dev.txt && pytest
```

## Not yet included (planned next)
- Gmail, Google Drive and Microsoft 365 data-source connectors (need Google / Microsoft app verification). Available now: local and network folders through the agent, Amazon / Flipkart / GST Portal connectors (`docs/CONNECTORS.md`; each needs its platform app or GSP account set up once), and email replies through Brevo inbound parsing.
- Column-mapping (Claude task 5) is available as an engine endpoint but not yet wired into source setup screens.
- Password reset by email, billing / subscription payments, and the in-app "Ask FlowIQ" assistant.
- Message Batches API for large nightly reviews (reviews run in real time, in parallel, within the run's time budget; anything not reviewed stays held for the next run).
- All 41 use cases (UC1-UC42 without UC35) are available to every company; the owner selects which to apply, per company.
- Rules are per company and edited in the web app (Rules tab); no limit on companies or use cases (`docs/ARCHITECTURE.md`).
- Validation on the golden datasets (Vardhan, Kaveri, Aanya) against the Cowork results: required before switching any client (`docs/DEPLOY.md`, step 9).
