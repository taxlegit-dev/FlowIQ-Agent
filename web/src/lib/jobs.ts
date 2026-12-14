import "server-only";
import { randomBytes } from "node:crypto";
import type postgres from "postgres";
import { db } from "./db";
import { seal, unseal } from "./crypto";
import { callEngine } from "./engine";
import { HttpError } from "./http";
import { bundleKey, getUrl, putUrl, removeObjects } from "./storage";
import { saveSuggestions, type Suggestion } from "./connectors";

/**
 * Job lifecycle (one company per job, one active job per company):
 *   queued --agent claims--> running --uploaded--> engine_ready --engine--> results_ready --agent claims--> storing --stored--> done
 * Any failure: retried with backoff up to MAX_ATTEMPTS, then failed. The server keeps status and counts only.
 * Attempts count every agent claim and every engine call, so a run that keeps failing or timing out (each engine call
 * spends API credit on reviews) stops after MAX_ATTEMPTS in total - it is never retried indefinitely.
 */
const MAX_ATTEMPTS = 3;
const ENGINE_LOCK = "10 minutes";          // longer than the engine's own time limit (300 s); after it, the call is counted as failed
export type Mode = "daily" | "on_demand" | "profile" | "recheck" | "actions" | "evidence";

type JobRow = {
  id: string; tenant_id: string; company_id: string; agent_id: string | null; status: string; mode: Mode; sync: boolean;
  full_sync: boolean; attempts: number; key_enc: string | null; company_key: string; tally_name: string; preview_only: boolean;
};

export async function enqueue(tenantId: string, companyId: string, mode: Mode, by?: string, opts: { sync?: boolean; fullSync?: boolean } = {}) {
  const sql = db();
  const [c] = await sql<{ agent_id: string | null; enabled: boolean }[]>`
    select agent_id, enabled from companies where id = ${companyId} and tenant_id = ${tenantId}`;
  if (!c) throw new HttpError(404, "company not found");
  if (!c.enabled) throw new HttpError(409, "this company is switched off");
  if (!c.agent_id) throw new HttpError(409, "no FlowIQ agent is connected for this company");
  const [active] = await sql<{ id: string }[]>`
    select id from jobs where company_id = ${companyId} and status in ('queued','running','engine_ready','processing','results_ready','storing')`;
  if (active) return { id: active.id, existing: true };
  const [j] = await sql<{ id: string }[]>`
    insert into jobs (tenant_id, company_id, agent_id, mode, status, sync, full_sync, key_enc, requested_by)
    values (${tenantId}, ${companyId}, ${c.agent_id}, ${mode}, 'queued', ${opts.sync ?? true}, ${opts.fullSync ?? false},
            ${seal(randomBytes(32).toString("base64"))}, ${by ?? null})
    on conflict do nothing returning id`;
  if (!j) throw new HttpError(409, "a run is already in progress for this company");
  await wakeAgent(tenantId, c.agent_id);
  await bump(companyId);
  return { id: j.id, existing: false };
}

/** Tell the company's agent there is work now (it otherwise looks every 15 s). Short-lived: an offline agent finds the
 *  job itself when it comes back. */
export async function wakeAgent(tenantId: string, agentId: string | null) {
  if (!agentId) return;
  await db()`insert into relay_requests (tenant_id, agent_id, kind, params_enc, expires_at)
             values (${tenantId}, ${agentId}, 'wake', ${seal("{}")}, now() + interval '60 seconds')`.catch(() => undefined);
}

/** Something changed for this company: open dashboards reload it. */
export async function bump(companyId: string) {
  await db()`update companies set change_seq = change_seq + 1 where id = ${companyId}`.catch(() => undefined);
}

/** Re-check the company on the data already on its PC (no Tally fetch, no reports) after an owner change.
 *  If a run is in progress the request is remembered and started as soon as that run is stored. */
export async function requestRecheck(tenantId: string, companyId: string, by?: string, mode: "recheck" | "actions" | "evidence" = "recheck") {
  const sql = db();
  const [active] = await sql<{ id: string }[]>`
    select id from jobs where company_id = ${companyId} and tenant_id = ${tenantId}
      and status in ('queued','running','engine_ready','processing','results_ready','storing')`;
  if (active) {
    await sql`update companies set recheck_requested_at = now() where id = ${companyId} and tenant_id = ${tenantId}`;
    return { queued_after: active.id };
  }
  const r = await enqueue(tenantId, companyId, mode, by, { sync: false });
  return { id: r.id };
}

/** The agent asks for work. Returns a run job (sync + upload) or a store job (download results), or null. */
export async function claimNext(agent: { id: string; tenant_id: string }) {
  return db().begin(async (sql) => {
    const [j] = await sql<JobRow[]>`
      select j.id, j.tenant_id, j.company_id, j.agent_id, j.status, j.mode, j.sync, j.full_sync, j.attempts, j.key_enc,
             c.company_key, c.tally_name, c.preview_only
      from jobs j join companies c on c.id = j.company_id
      where j.agent_id = ${agent.id} and j.tenant_id = ${agent.tenant_id}
        and j.status in ('queued','results_ready') and j.next_attempt_at <= now()
      order by j.created_at for update of j skip locked limit 1`;
    if (!j || !j.key_enc) return null;
    const key_b64 = unseal(j.key_enc);
    if (j.status === "queued") {
      await sql`update jobs set status = 'running', attempts = attempts + 1, updated_at = now() where id = ${j.id}`;
      return {
        id: j.id, type: "run", company_key: j.company_key, tally_name: j.tally_name, mode: j.mode, sync: j.sync, full_sync: j.full_sync,
        key_b64, upload_url: await putUrl(bundleKey(j.tenant_id, j.id, "in"), 3 * 3600), max_bundle_bytes: 250 * 1024 * 1024,
      };
    }
    await sql`update jobs set status = 'storing', updated_at = now() where id = ${j.id}`;
    return { id: j.id, type: "store", company_key: j.company_key, key_b64, download_url: await getUrl(bundleKey(j.tenant_id, j.id, "out"), 3600) };
  });
}

const STEP_EVENTS = new Set(["started", "synced"]);

/** Progress reported by the agent. Only legal transitions are accepted. Returns true when the engine should start. */
export async function agentEvent(agent: { id: string; tenant_id: string }, jobId: string, event: string, info: Record<string, unknown>) {
  const r = await agentEventInner(agent, jobId, event, info);
  const [c] = await db()<{ company_id: string }[]>`select company_id from jobs where id = ${jobId}`;
  if (c) await bump(c.company_id);                       // open dashboards follow the run step by step
  return r;
}

async function agentEventInner(agent: { id: string; tenant_id: string }, jobId: string, event: string, info: Record<string, unknown>) {
  const sql = db();
  const [j] = await sql<{ status: string; attempts: number; tenant_id: string }[]>`
    select status, attempts, tenant_id from jobs where id = ${jobId} and agent_id = ${agent.id} and tenant_id = ${agent.tenant_id}`;
  if (!j) throw new HttpError(404, "job not found");
  const stepInfo = sql.json({ [event]: { at: new Date().toISOString(), ...pickNumbers(info) } });
  if (STEP_EVENTS.has(event) && j.status === "running") {
    await sql`update jobs set steps = steps || ${stepInfo}, updated_at = now() where id = ${jobId}`;
    return false;
  }
  if (event === "uploaded" && j.status === "running") {
    await sql`update jobs set status = 'engine_ready', steps = steps || ${stepInfo}, updated_at = now() where id = ${jobId}`;
    return true;
  }
  if (event === "stored" && j.status === "storing") {
    await sql`update jobs set status = 'done', key_enc = null, steps = steps || ${stepInfo}, updated_at = now() where id = ${jobId}`;
    await removeObjects([bundleKey(j.tenant_id, jobId, "in"), bundleKey(j.tenant_id, jobId, "out")]).catch(() => undefined);
    // an owner change made while this run was in progress: re-check now, on the data just stored
    const [c] = await sql<{ company_id: string; requested_by: string | null }[]>`
      update companies c set recheck_requested_at = null from jobs j
      where j.id = ${jobId} and c.id = j.company_id and c.recheck_requested_at is not null and c.recheck_requested_at > j.created_at
      returning c.id as company_id, j.requested_by`;
    if (c) await enqueue(j.tenant_id, c.company_id, "recheck", c.requested_by ?? undefined, { sync: false }).catch(() => undefined);
    else {
      // documents still waiting to be read (more new files than one run reads): read the next batch now
      const [d] = await sql<{ company_id: string; pending: number; read: number }[]>`
        select company_id, coalesce((summary->>'documents_pending')::int, 0) as pending, coalesce((summary->>'documents_read')::int, 0) as read
        from jobs where id = ${jobId}`;
      if (d && d.pending > 0 && d.read > 0) await enqueue(j.tenant_id, d.company_id, "evidence", undefined, { sync: false }).catch(() => undefined);
    }
    return false;
  }
  if (event === "failed" && (j.status === "running" || j.status === "storing")) {
    const error = String(info.error ?? "agent reported a failure").slice(0, 300);
    if (j.status === "storing") {
      await sql`update jobs set status = 'results_ready', error = ${error}, next_attempt_at = now() + interval '5 minutes', updated_at = now() where id = ${jobId}`;
    } else {
      await retryOrFail(jobId, j.attempts, error, "queued");
    }
    return false;
  }
  throw new HttpError(409, `event ${event} is not valid while the job is ${j.status}`);
}

function pickNumbers(o: Record<string, unknown>) {
  return Object.fromEntries(Object.entries(o).filter(([, v]) => typeof v === "number").slice(0, 10));
}

async function retryOrFail(jobId: string, attempts: number, error: string, retryStatus: "queued" | "engine_ready") {
  const sql = db();
  if (attempts < MAX_ATTEMPTS) {
    await sql`update jobs set status = ${retryStatus}, error = ${error}, updated_at = now(),
              next_attempt_at = now() + make_interval(mins => ${15 * attempts}) where id = ${jobId}`;
  } else {
    await fail(jobId, error);
  }
}

async function fail(jobId: string, error: string) {
  const [j] = await db()<{ tenant_id: string }[]>`
    update jobs set status = 'failed', error = ${error}, key_enc = null, updated_at = now() where id = ${jobId} returning tenant_id`;
  if (j) await removeObjects([bundleKey(j.tenant_id, jobId, "in"), bundleKey(j.tenant_id, jobId, "out")]).catch(() => undefined);
}

type EngineOut = { status: string; steps: Record<string, string>; summary: Record<string, unknown>; seconds: number };

/** Run the engine for one uploaded bundle. Safe to call concurrently: the row lock decides who runs it. */
export async function advance(jobId: string) {
  const sql = db();
  const [claimed] = await sql<{ id: string }[]>`
    update jobs set status = 'processing', attempts = attempts + 1, locked_until = now() + ${ENGINE_LOCK}::interval, updated_at = now()
    where id = ${jobId} and key_enc is not null and status = 'engine_ready' and next_attempt_at <= now()
    returning id`;
  if (!claimed) return;
  const [row] = await sql<(JobRow & { min_conf: string; drop_amt: string; timezone: string | null })[]>`
    select j.id, j.tenant_id, j.agent_id, j.mode, j.attempts, j.key_enc, c.id as company_id, c.company_key, c.tally_name, c.preview_only, c.timezone,
           t.review_min_confidence as min_conf, t.review_drop_amount as drop_amt
    from jobs j join companies c on c.id = j.company_id join tenants t on t.id = j.tenant_id where j.id = ${jobId}`;
  if (!row?.key_enc) return;
  const ucs = await sql<{ uc_id: string }[]>`select uc_id from company_usecases where company_id = ${row.company_id} and active`;
  const res = await callEngine<EngineOut>("/v1/run", {
    job_id: row.id, company_key: row.company_key, tally_name: row.tally_name, mode: row.mode, preview_only: row.preview_only, timezone: row.timezone || "Asia/Kolkata",
    active_use_cases: ucs.map((u) => u.uc_id),
    bundle_url: await getUrl(bundleKey(row.tenant_id, row.id, "in"), 900),
    result_url: await putUrl(bundleKey(row.tenant_id, row.id, "out"), 900),
    key_b64: unseal(row.key_enc),
    policy: { min_confidence: Number(row.min_conf), drop_review_amount: Number(row.drop_amt) },
  });
  if (res.ok) {
    await sql`update jobs set status = 'results_ready', summary = ${sql.json(res.data.summary as postgres.JSONValue)},
              steps = steps || ${sql.json({ engine: { ...res.data.steps, seconds: res.data.seconds } })},
              error = null, locked_until = null, updated_at = now() where id = ${jobId}`;
    await removeObjects([bundleKey(row.tenant_id, row.id, "in")]).catch(() => undefined);
    const sugg = (res.data.summary as { connector_suggestions?: Suggestion[] }).connector_suggestions;
    if (Array.isArray(sugg)) await saveSuggestions(row.tenant_id, row.company_id, sugg).catch((e) => console.warn("suggestions", e instanceof Error ? e.message : e));
    await wakeAgent(row.tenant_id, row.agent_id);           // the agent collects the results now, not at its next 15 s look
    await bump(row.company_id);
    return;
  }
  if (res.status === 422) return fail(jobId, res.error.slice(0, 300));          // data problem: retrying will not help
  await retryOrFail(jobId, row.attempts, `processing failed: ${res.error}`.slice(0, 300), "engine_ready");
}

/** Cron: start pending engine runs, recover stuck jobs, purge expired transient rows. */
export async function sweep() {
  const sql = db();
  // an engine call that never answered (the function was stopped at its time limit): a failed attempt, retried with backoff
  // or failed once MAX_ATTEMPTS is reached - never re-run straight away, which would pay for the same reviews again
  const timedOut = await sql<{ id: string; attempts: number }[]>`
    update jobs set locked_until = null, updated_at = now()
    where status = 'processing' and locked_until < now() returning id, attempts`;
  for (const t of timedOut) await retryOrFail(t.id, t.attempts, "processing failed: the engine did not answer in time", "engine_ready");
  const ready = await sql<{ id: string }[]>`
    select id from jobs where status = 'engine_ready' and next_attempt_at <= now()
    order by updated_at limit 2`;
  for (const r of ready) await advance(r.id);
  const stuck = await sql<{ id: string }[]>`
    select id from jobs where status in ('running','storing') and updated_at < now() - interval '8 hours'`;
  for (const s of stuck) await fail(s.id, "the agent stopped responding during this run");
  await sql`delete from relay_requests where expires_at < now()`;
  await sql`delete from agent_pairings where expires_at < now() - interval '1 day'`;
  await sql`delete from reply_routes where expires_at < now()`;
  await sql`delete from connector_signins where expires_at < now()`;
  await sql`delete from rate_limits where window_start < now() - interval '1 day'`;
  return { advanced: ready.length, timed_out: timedOut.length, failed_stuck: stuck.length };
}

/** Cron: queue the daily run for each company whose local run time has passed today. */
export async function schedule() {
  const sql = db();
  const due = await sql<{ id: string; tenant_id: string; today: string }[]>`
    select id, tenant_id, (now() at time zone timezone)::date::text as today from companies
    where enabled and agent_id is not null
      and (last_scheduled_on is null or last_scheduled_on < (now() at time zone timezone)::date)
      and (now() at time zone timezone)::time >= run_time`;
  let queued = 0;
  for (const c of due) {
    try {
      await enqueue(c.tenant_id, c.id, "daily");
      queued++;
    } catch (e) {
      console.warn("schedule skipped", c.id, e instanceof Error ? e.message : e);
    }
    await sql`update companies set last_scheduled_on = ${c.today} where id = ${c.id}`;
  }
  return { queued };
}
