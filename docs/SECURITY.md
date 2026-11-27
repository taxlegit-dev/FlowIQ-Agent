# Security and data handling

| Area | Control |
| --- | --- |
| Business data | Stays on the client's system. Leaves only as a per-run bundle, AES-256-GCM encrypted with a per-job key (job id bound as associated data), through presigned S3 URLs; deleted at job end, 1-day lifecycle backstop. The key is stored sealed in Postgres only while the job runs |
| Server database | Accounts, configuration, job status and counts, audit events (who/what/when, no amounts, party names or text). Relay payloads are sealed (AES-GCM) and deleted on read or expiry |
| IP | Use-case scripts, rules, prompts and report builders exist only in the engine. The agent ships only the Tally connector and storage scripts and a rules file with global data-health settings |
| Claude API | Engine-only, minimal context per judgement, zero-data-retention arrangement (request before go-live), outputs schema-validated |
| Users | scrypt password hashes, 12+ character passwords, login rate limit and lock-out, HS256 sessions (12 h, httpOnly, SameSite=Lax, Secure), session version re-checked on every request, roles owner / checker / maker / viewer |
| Agents | Device-code pairing approved by an owner; 256-bit bearer token stored only as SHA-256; handed over once; revocable; every agent request scoped to its tenant and companies |
| Engine | HMAC-SHA256 signed requests with 5-minute replay window; storage URLs restricted to an allow-list; bundle extraction refuses absolute paths, `..`, links, foreign companies and oversize content; subprocesses run with a minimal environment |
| Agent local | Settings encrypted with a DPAPI-protected key (Windows user bound); setup page on 127.0.0.1 only, per-session token, Host/Origin checks (CSRF / DNS rebinding), strict CSP; no inbound ports |
| Tally | Read-only connector (Export requests only, enforced in the existing `_guard`); write-back only for owner-approved entries, companies switched on locally, allowed operations, amount cap; public Tally addresses refused unless explicitly accepted |
| Sending | Nothing is sent without approval by an owner or checker; one send per action per day (idempotency); preview-only companies cannot send |
| Web | CSP, HSTS, frame denial, no-sniff, strict referrer; JSON body limits; Zod validation on every input; errors never echo data |
| Legal | Data processing agreement and privacy notice for clients (DPDP Act); disclose that run data transits FlowIQ's servers and the Claude API without being stored |
