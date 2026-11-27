# FlowIQ platform architecture

One rule decides where everything runs: **anything that touches raw Tally data or must keep it lives in the desktop
agent; anything that detects, judges or reports runs on FlowIQ's servers and keeps no business data after a run.**

```
 Browser ──HTTPS──► FlowIQ web app (Next.js, Vercel) ──► Postgres (accounts, config, run metadata only)
                         │  ▲                    │
          signed HMAC    │  │ outbound HTTPS     │ presigned URLs (encrypted bundles only, deleted after each job)
                         ▼  │ (agent polls)      ▼
                  FlowIQ engine (Python, Vercel)  S3 transfer bucket
                         │                       ▲
                         ▼                       │ encrypted bundle up / results down
                  Anthropic Claude API     FlowIQ Desktop Agent (Windows) ──► TallyPrime (local or server mode)
                  (zero data retention)          │
                                                 ▼
                                    Local store on the user's system (all data, findings, actions, reports)
```

## Component roles

| Component | Folder | Does | Never does |
| --- | --- | --- | --- |
| **FlowIQ frontend** | `web/src/app`, `web/src/components` | Sign-in, companies, use-case activation, findings, Action Hub approvals, reports download, connections, settings. Every data view is fetched live from the agent | Hold logic or business data; send anything without a person's approval |
| **Backend APIs** | `web/src/app/api`, `web/src/lib` | Auth and roles, tenants (no limit on companies or use cases), device pairing, agent heartbeat, job orchestration, relay between browser and agent, Brevo email and SmartPing WhatsApp sending, inbound reply webhook, audit log | Store Tally data, findings, amounts, party names, message text or reports |
| **Engine** | `engine/` | Runs the existing use-case scripts (`engine/legacy`, unchanged) on one company's bundle in a temporary folder, calls Claude for every judgement, builds actions, MIS and reports, returns an encrypted result, wipes everything | Keep any data after the job; accept unsigned requests; download from non-allow-listed hosts |
| **Claude API** | `engine/flowiq_engine/ai` | Judgement only: finding review, penalty-ledger classification, applicability review, reply classification, column mapping (see `docs/CLAUDE_TASKS.md`) | Detect findings, calculate amounts, send messages, write to Tally |
| **Desktop agent** | `agent/` | Pairing, TallyPrime connection (local or server mode), read-only Tally sync (existing connector), local encrypted settings, folder sources, data bundles, storing results, answering the web app from local files, approved Tally write-back | Run use-case logic; hold prompts or full rules; open inbound ports |
| **Local storage** | `%LOCALAPPDATA%\FlowIQ\Agent\automation\companies\<id>\` | The existing layout: `mirror/`, `data/`, `state/`, `findings/`, `review/`, `actions/`, `evidence/`, `profile/`, `outcomes/`, `history/`, `reports/` | Leave the PC except as an encrypted per-run bundle |
| **Schedulers** | `web/vercel.json`, `agent/flowiq_agent/service.py` | Vercel Cron every 15 min queues each company's daily run at its local run time; every 5 min advances and recovers jobs and purges expired rows. The agent polls for jobs (15 s), web requests (3 s) and sends a heartbeat (60 s) | Use Claude Cowork scheduled tasks |

## A daily run

1. **Cron** (`/api/cron/schedule`) queues a job when the company's run time passes (one active job per company).
2. **Agent** claims it, syncs Tally with the existing mirror + commit scripts (`TALLY_HOST`/`TALLY_PORT` from the saved connection), copies folder sources into `evidence/`, packs the company folder, encrypts it (AES-256-GCM, per-job key, job id as associated data) and uploads it to a one-time presigned URL.
3. **Backend** marks the job `engine_ready` and calls the **engine** (HMAC-signed) right after responding; the 5-minute cron retries if needed.
4. **Engine** decrypts into a temporary folder, writes the activation list over the company rules (only active use cases run), then: penalty-ledger classification (Claude) → use-case rules → owner decisions → evidence index → **finding review (Claude, mandatory)** → applicability review on first run (Claude) → actions → MIS → reports. It encrypts the results, uploads them, deletes the folder and returns counts only.
5. **Agent** downloads, verifies and writes the results into the company folder.
6. **Backend** deletes both transfer objects; the job keeps status and counts.

## Approvals (nothing leaves without one)

Browser → backend → agent (`approve`): the agent returns the exact message from the prepared action (recipients from Tally / contact sheets). The backend sends it through **Brevo** (email, reply-to routed back for classification) or **SmartPing** (WhatsApp payment reminder), then tells the agent to record it in `actions/db_export.json`, the same file the existing action engine already reads. Tally entries are queued and posted on the PC by the existing `tally_write.py`, only for companies switched on in the agent, only allowed operations, under the amount cap.

## What reuses the existing automation unchanged

`engine/legacy/` is the current package (`scripts/`, `config/`, `RULES_INPUT.xlsx`) copied as is. The engine and the agent call the same scripts and CLI steps the Cowork runbook used (`daily_run.py --step …`, `finding_review.py record`, `rules_sheet.py penalty-*`, `company_profile.py run`, `tally_write.py`, `whatsapp_send.reminders`). The Cowork-only parts (Artifact dashboard, ArtifactData, Cowork scheduled tasks, Gmail/Drive connectors, computer-use installer) are replaced by the web app, Postgres, Vercel Cron, Brevo/SmartPing and the signed installer.

### Companies, use cases and rules (per company)
- An account can hold any number of companies. Every company has all 41 use cases available; the owner ticks the ones to
  apply (Use cases tab, with Select all / Clear all). Only ticked use cases run, fetch data or appear in reports.
- Each company has its own rules (thresholds, materiality, severity bands, owner roles and SLAs, extra checks such as
  `UC5 msme_in_uc18`, `UC6 rcm_and_blocked_checks`, `UC7 open_po_checks`, `mis.financials`). The Rules tab shows the value in
  force (FlowIQ default unless changed for this company), lets the owner change or reset each one, and applies the company
  profile's suggestions (each measured on the company's own data). Download as Excel gives the same rules as RULES_INPUT.
- Where they live: the company's own file on its PC (`automation/config/companies/<id>/rules.yaml`, merged over the global
  `config/rules.yaml` by the use cases). Flow: web app -> agent (`rules_get`) -> engine `/v1/rules` (validates with
  `rules_sheet.py`, stateless) -> agent (`rules_put`: stale copies refused, previous file kept as `.bak_<time>`, change log in
  `logs/rules_changes.jsonl`). The central database stores no rule values; the audit log records which rules changed.
- A save during a run is safe: the agent re-applies the owner's changes over the rules file the engine returns.
