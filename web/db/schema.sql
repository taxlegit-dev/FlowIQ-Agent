-- FlowIQ central database. Holds accounts, configuration and run metadata ONLY.
-- No Tally data, findings, amounts, party names, messages or reports are stored here: those stay on the user's PC.
-- Idempotent: safe to run on every deploy (scripts/migrate.mjs).

create extension if not exists pgcrypto;
create extension if not exists citext;

create table if not exists tenants (
  id uuid primary key default gen_random_uuid(),
  name text not null check (length(name) between 2 and 120),
  plan text not null default 'standard',
  -- review gate (Claude finding review): a drop below min_confidence, or at/above drop_review_amount (INR), goes to the owner
  review_min_confidence numeric(3,2) not null default 0.70 check (review_min_confidence between 0 and 1),
  review_drop_amount numeric(14,2) not null default 100000 check (review_drop_amount >= 0),
  sender_name text, sender_email citext, reply_to citext,          -- Brevo sender (verified in Brevo) and reply-to
  created_at timestamptz not null default now()
);
-- No plan limits: any number of companies per account, and every use case available to every company (the owner selects).
alter table tenants drop column if exists company_quota;
alter table tenants drop column if exists usecase_quota;

create table if not exists users (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  email citext not null unique,
  name text not null,
  password_hash text not null,
  role text not null check (role in ('owner','checker','maker','viewer')),
  session_version int not null default 1,
  failed_logins int not null default 0,
  locked_until timestamptz,
  created_at timestamptz not null default now(),
  last_login_at timestamptz
);
create index if not exists users_tenant on users(tenant_id);

create table if not exists agents (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  name text not null,
  token_hash text not null unique,                    -- sha256 of the bearer token; the token itself is never stored
  version text, os text,
  tally jsonb not null default '{}'::jsonb,           -- mode, host, port, ok, code, message, open company names
  last_seen_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz not null default now()
);
create index if not exists agents_tenant on agents(tenant_id);

create table if not exists agent_pairings (
  device_code_hash text primary key,
  user_code text not null unique,
  agent_name text not null,
  tenant_id uuid references tenants(id) on delete cascade,
  approved_by uuid references users(id),
  status text not null default 'pending' check (status in ('pending','approved','denied','claimed')),
  token_enc text,                                     -- encrypted token handed over once at poll, then cleared
  agent_id uuid references agents(id) on delete cascade,
  expires_at timestamptz not null,
  created_at timestamptz not null default now()
);

create table if not exists companies (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid references agents(id) on delete set null,
  tally_name text not null,
  company_key text not null check (company_key ~ '^[A-Za-z0-9._-]{1,80}$'),
  enabled boolean not null default true,
  preview_only boolean not null default false,
  tally_write boolean not null default false,
  run_time time not null default '07:30',             -- daily run, in timezone
  timezone text not null default 'Asia/Kolkata',
  last_scheduled_on date,
  created_at timestamptz not null default now(),
  unique (tenant_id, company_key)
);

-- An owner change (Keep / Drop, a rule, a use case) asks for a quick re-check on the data already on the PC. If a run is
-- in progress, the request is remembered here and a re-check starts as soon as that run is stored.
alter table companies add column if not exists recheck_requested_at timestamptz;

create table if not exists company_usecases (
  company_id uuid not null references companies(id) on delete cascade,
  uc_id text not null check (uc_id ~ '^UC[0-9]{1,3}$'),
  active boolean not null default false,
  changed_by uuid references users(id),
  changed_at timestamptz not null default now(),
  primary key (company_id, uc_id)
);

create table if not exists sources (
  tenant_id uuid not null references tenants(id) on delete cascade,
  company_id uuid not null references companies(id) on delete cascade,
  kind text not null,
  label text not null,
  reported_at timestamptz not null default now(),
  primary key (company_id, kind, label)
);

create table if not exists jobs (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  company_id uuid not null references companies(id) on delete cascade,
  agent_id uuid references agents(id) on delete set null,
  mode text not null check (mode in ('daily','on_demand','profile','recheck')),
  status text not null check (status in ('queued','running','engine_ready','processing','results_ready','storing','done','failed','cancelled')),
  sync boolean not null default true,
  full_sync boolean not null default false,
  attempts int not null default 0,
  next_attempt_at timestamptz not null default now(),
  locked_until timestamptz,
  key_enc text,                                       -- per-job bundle key, encrypted; cleared when the job ends
  steps jsonb not null default '{}'::jsonb,
  summary jsonb not null default '{}'::jsonb,         -- counts only (findings, kept, dropped, needs_owner, use-case status)
  error text,
  requested_by uuid references users(id),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
alter table jobs drop constraint if exists jobs_mode_check;
alter table jobs add constraint jobs_mode_check check (mode in ('daily','on_demand','profile','recheck','actions','evidence'));
-- live dashboard: bumped on every change to a company (job status, send, reply, delivery, decision); pages watch it
alter table companies add column if not exists change_seq bigint not null default 0;

create index if not exists jobs_claim on jobs(agent_id, status, next_attempt_at);
create index if not exists jobs_company on jobs(company_id, created_at desc);
create unique index if not exists jobs_one_active on jobs(company_id) where status in ('queued','running','engine_ready','processing','results_ready','storing');

create table if not exists relay_requests (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid not null references agents(id) on delete cascade,
  kind text not null,
  params_enc text not null,
  status text not null default 'pending' check (status in ('pending','taken','done')),
  response_enc text,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null
);
create index if not exists relay_agent on relay_requests(agent_id, status, expires_at);

create table if not exists reply_routes (                -- maps a reply-to token to the action it answers (no content)
  token text primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  company_id uuid not null references companies(id) on delete cascade,
  finding_id text not null,
  expires_at timestamptz not null
);

create table if not exists deliveries (                  -- idempotency and audit for sends (no message content)
  idem_key text primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  company_id uuid not null references companies(id) on delete cascade,
  channel text not null check (channel in ('email','whatsapp')),
  status text not null,
  provider_ref text,
  created_at timestamptz not null default now()
);
-- which action and step a send belongs to, so the provider's delivery events (delivered, bounced, opened) reach it
alter table deliveries add column if not exists finding_id text;
alter table deliveries add column if not exists step text;
alter table deliveries add column if not exists provider_status text;
create index if not exists deliveries_provider_ref on deliveries (provider_ref) where provider_ref is not null;

create table if not exists audit_events (
  id bigserial primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  actor text not null,
  event text not null,
  ref text,
  at timestamptz not null default now()
);
create index if not exists audit_tenant on audit_events(tenant_id, at desc);

create table if not exists rate_limits (
  key text primary key,
  count int not null,
  window_start timestamptz not null
);

-- ---- third-party connectors (Amazon, Flipkart, GST Portal ...). Connections are made and kept on the client's PC by the FlowIQ
-- agent (the sign-in encrypted there); the agent reports each one's status here so the web app can show it. No sign-in and no
-- platform data is stored here. One row per company and connector.
create table if not exists connections (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  company_id uuid not null references companies(id) on delete cascade,
  provider text not null check (provider ~ '^[a-z][a-z0-9_]{1,30}$'),
  status text not null default 'connected' check (status in ('connected','error','expired')),
  mode text not null default 'flowiq' check (mode in ('flowiq','own')),   -- signed in with FlowIQ's app, or the company's own app
  account_label text,                                -- what the owner recognises (seller id, GSTIN) - no secret
  options jsonb not null default '{}'::jsonb,        -- non-secret settings: region, marketplace, GSTIN, session end
  agent_id uuid references agents(id) on delete set null,
  last_fetch_at timestamptz,
  last_files int,
  last_error text,
  connected_at timestamptz,
  updated_at timestamptz not null default now(),
  unique (company_id, provider)
);
-- an earlier version kept the sign-in here: removed (the agent keeps it on the PC now)
alter table connections drop column if exists secret_enc;
alter table connections drop column if exists access_enc;
alter table connections drop column if exists access_expires_at;
alter table connections drop column if exists connected_by;
alter table connections add column if not exists mode text not null default 'flowiq';
alter table connections add column if not exists agent_id uuid references agents(id) on delete set null;
delete from connections where status not in ('connected','error','expired');
create index if not exists connections_tenant on connections(tenant_id);

-- Which connections would complete a company's analysis (from the engine's run summary: counts only). Gone from the next
-- run = no longer suggested; dismissed by the owner = not shown again until the reason changes strength.
create table if not exists connection_suggestions (
  company_id uuid not null references companies(id) on delete cascade,
  tenant_id uuid not null references tenants(id) on delete cascade,
  provider text not null,
  strength text not null,
  vouchers int not null default 0,
  months_without_gstr2b int not null default 0,
  use_cases text[] not null default '{}',
  blocked_use_cases text[] not null default '{}',
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  dismissed_at timestamptz,
  primary key (company_id, provider)
);

-- "Sign in with FlowIQ" in progress (started by an agent): the one-time state of the platform's consent page, then the sign-in
-- the platform returned, sealed, until that agent collects it (once - the row is deleted as it is handed over). Minutes only.
drop table if exists connector_states;
create table if not exists connector_signins (
  state_hash text primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid not null references agents(id) on delete cascade,
  company_key text not null,
  provider text not null,
  status text not null default 'waiting' check (status in ('waiting','ready','failed')),
  grant_enc text,                                    -- the platform's sign-in, sealed, until the agent collects it
  error text,
  expires_at timestamptz not null
);

