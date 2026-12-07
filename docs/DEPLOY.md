# Deploying FlowIQ

Two Vercel projects from one GitHub repository, one Postgres database, one S3 bucket, Brevo, SmartPing, and the Windows agent.

## 1. Push to GitHub
```
cd flowiq-platform
git init && git add . && git commit -m "FlowIQ platform v1"
git branch -M main && git remote add origin git@github.com:<org>/flowiq-platform.git && git push -u origin main
```

## 2. Database (Postgres 14+)
AWS RDS (ap-south-1), Neon or Vercel Postgres. Then from your machine:
```
cd web && npm ci && DATABASE_URL=postgres://... npm run db:migrate      # idempotent; run again after schema changes
```

## 3. Transfer bucket (S3, ap-south-1)
- Private bucket, Block Public Access on, default encryption SSE-S3.
- Lifecycle rule: expire all objects after **1 day** (bundles are also deleted at the end of each job).
- IAM user for FlowIQ with only `s3:PutObject`, `s3:GetObject`, `s3:DeleteObject` on `arn:aws:s3:::<bucket>/*`.
- No CORS needed (the agent and the engine use presigned URLs directly; browsers never touch the bucket).

## 4. Engine project (Vercel)
- New project → import the repo → **Root Directory `engine`** → Framework "Other". Python runtime is detected from `requirements.txt` (`.python-version` = 3.12).
- Plan: **Pro** (the run needs up to 300 s; `vercel.json` sets `maxDuration: 300`, 3 GB memory).
- Environment: `ENGINE_SHARED_SECRET` (same as web), `ANTHROPIC_API_KEY`, optional `FLOWIQ_MODEL_REVIEW` (Opus), `FLOWIQ_MODEL_DOCUMENTS` (Sonnet), `FLOWIQ_MODEL_LIGHT` (Haiku),
  `FLOWIQ_STORAGE_HOSTS=.amazonaws.com` (allow-list for bundle URLs), `FLOWIQ_JOB_BUDGET_SECONDS=270`.
  API-credit limits (optional, defaults shown): `FLOWIQ_REVIEW_MAX_PER_RUN=60` (findings reviewed per run, largest first; the rest wait for the next run), `FLOWIQ_REVIEW_MAX_TURNS=4`, `FLOWIQ_TOOL_RESULT_MAX_CHARS=6000`. Set a monthly spend limit on the Claude Console as well.
- Check: `https://<engine>/healthz` → `{"ok": true, "ai_configured": true}`.
- Very large companies (runs longer than 300 s): the same engine runs unchanged as a container (`uvicorn api.index:app`) on AWS ECS/App Runner; point `ENGINE_URL` there.

## 5. Web project (Vercel)
- New project → same repo → **Root Directory `web`** → Framework Next.js.
- Environment: everything in `web/.env.example` (generate secrets with `openssl rand -base64 48`; `APP_ENCRYPTION_KEY` with `openssl rand -base64 32`).
- Crons are declared in `web/vercel.json` (every 15 and 5 minutes; needs Pro for sub-daily crons). Vercel sends `CRON_SECRET` automatically.
- Domain: e.g. `app.flowiq.in`; set `APP_URL` to it.
- Check: `https://<web>/api/health` → `{"ok": true}`; sign up at `/signup` (set `SIGNUP_ENABLED=false` after creating your accounts if you want invite-only).

## 6. Brevo (email)
- API key → `BREVO_API_KEY`. Verify the sender domain (SPF, DKIM, DMARC) and sender address; set it in Settings or `BREVO_DEFAULT_SENDER_EMAIL`.
- Reply capture (optional, recommended): add an inbound domain such as `reply.flowiq.in` (MX to Brevo), create an inbound parsing webhook to
  `https://<web>/api/webhooks/brevo-inbound?token=<BREVO_INBOUND_SECRET>`, set `BREVO_INBOUND_DOMAIN` and `BREVO_INBOUND_SECRET`.
  Replies are classified by Claude and recorded on the client's PC (`evidence/replies.csv`).

## 7. SmartPing (WhatsApp)
- Create and get approval for the payment-reminder template with 6 parameters (customer, company, amount, bills, due date, days overdue; same as the existing `config/whatsapp.json`).
- Set `SMARTPING_API_URL`, `SMARTPING_API_KEY`, `SMARTPING_CAMPAIGN`, `SMARTPING_DESTINATION_FORMAT`.

## 8. Desktop agent (Windows)
```
cd agent
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1     # builds dist\FlowIQAgent with an embedded Python
```
Sign the output with your code-signing certificate and wrap it in your installer (or ship the folder with `install.ps1`).
On the client PC (or the Tally server): run `install.ps1` → the setup page opens → **Connect this computer** (approve the code at
`/device`) → **TallyPrime connection**: Local or Server → Test → tick companies → Save → optionally add folders.

## 9. Validate before switching any client from Cowork
1. Load the golden datasets (Vardhan, Kaveri, Aanya) into TallyPrime, pair an agent, select the companies, activate the same use cases.
2. Run each company (Run now) and compare with the Cowork results: findings per use case, planted exceptions found, kept/dropped counts and reasons.
3. Run FlowIQ beside Cowork on the pilot company for 2-4 weeks; switch when the agreement meets your bar.

## Local development (with MinIO and PostgreSQL)
```
docker compose up -d minio minio-init postgres     # starts MinIO (S3) and PostgreSQL
cd web && cp .env.example .env.local && npm ci && npm run storage:init && npm run db:migrate && npm run dev
cd engine && pip install -r requirements-dev.txt && pytest && uvicorn api.index:app --port 3200
cd agent && pip install -r requirements-dev.txt && pytest && python -m flowiq_agent setup
```
