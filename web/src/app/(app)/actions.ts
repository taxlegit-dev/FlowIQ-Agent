"use server";
import { revalidatePath } from "next/cache";
import { z } from "zod";
import { audit } from "@/lib/audit";
import { requireUser } from "@/lib/auth";
import { isUseCase, USE_CASES } from "@/lib/catalogue";
import { hashPassword, randomToken, seal, sha256 } from "@/lib/crypto";
import { db } from "@/lib/db";
import { env } from "@/lib/env";
import { HttpError } from "@/lib/http";
import { advance, bump, enqueue, requestRecheck } from "@/lib/jobs";
import { sendEmail, sendWhatsApp } from "@/lib/notify";
import { callEngine } from "@/lib/engine";
import { ask } from "@/lib/relay";

export type Result<T = unknown> = { ok: true; data: T } | { ok: false; error: string };

async function safe<T>(fn: () => Promise<T>): Promise<Result<T>> {
  try {
    return { ok: true, data: await fn() };
  } catch (e) {
    if (e instanceof HttpError || e instanceof z.ZodError || (e instanceof Error && e.message.startsWith("You do not")))
      return { ok: false, error: e instanceof z.ZodError ? (e.issues[0]?.message ?? "invalid input") : e.message };
    console.error("action failed", e instanceof Error ? e.name : e);
    return { ok: false, error: "Something went wrong. Please try again." };
  }
}

const Id = z.string().uuid();

async function companyFor(tenantId: string, companyId: string) {
  const [c] = await db()<{ id: string; company_key: string; agent_id: string | null; tally_name: string }[]>`
    select id, company_key, agent_id, tally_name from companies where id = ${Id.parse(companyId)} and tenant_id = ${tenantId}`;
  if (!c) throw new HttpError(404, "company not found");
  if (!c.agent_id) throw new HttpError(409, "No FlowIQ agent is connected for this company.");
  return c as typeof c & { agent_id: string };
}

/* ----------------------------------------------------------------- runs and use cases */

/** After an owner change: re-check this company on the data already on its PC. Never fails the change itself. */
async function recheck(tenantId: string, companyId: string, by: string, mode: "recheck" | "actions" | "evidence" = "recheck") {
  try {
    const r = await requestRecheck(tenantId, companyId, by, mode);
    revalidatePath(`/companies/${companyId}`);
    return "queued_after" in r ? "after_current_run" : "started";
  } catch {
    return "not_started";
  }
}

export async function runNow(companyId: string, mode: "on_demand" | "profile" = "on_demand") {
  return safe(async () => {
    const u = await requireUser("checker");
    const r = await enqueue(u.tenant_id, Id.parse(companyId), mode, u.id);
    if (r.existing) {
      await db()`update jobs set next_attempt_at = now(), locked_until = null where id = ${r.id} and status = 'engine_ready'`;
      void advance(r.id);
    }
    await audit(u.tenant_id, u.email, `run.${mode}`, r.id);
    revalidatePath(`/companies/${companyId}`);
    revalidatePath("/dashboard");
    revalidatePath("/");
    return r;
  });
}

export async function setUseCase(companyId: string, ucId: string, active: boolean) {
  return safe(async () => {
    const u = await requireUser("owner");
    if (!isUseCase(ucId)) throw new HttpError(400, "unknown use case");
    const [c] = await db()<{ id: string }[]>`select id from companies where id = ${Id.parse(companyId)} and tenant_id = ${u.tenant_id}`;
    if (!c) throw new HttpError(404, "company not found");
    await db()`insert into company_usecases (company_id, uc_id, active, changed_by) values (${c.id}, ${ucId}, ${active}, ${u.id})
               on conflict (company_id, uc_id) do update set active = excluded.active, changed_by = excluded.changed_by, changed_at = now()`;
    await audit(u.tenant_id, u.email, active ? "usecase.on" : "usecase.off", `${companyId}:${ucId}`);
    revalidatePath(`/companies/${companyId}`);
    revalidatePath("/dashboard");
    revalidatePath("/");
    return { active, recheck: await recheck(u.tenant_id, c.id, u.id) };
  });
}

/** Select or clear every use case of one company in one step (other companies are not touched). */
export async function setAllUseCases(companyId: string, active: boolean) {
  return safe(async () => {
    const u = await requireUser("owner");
    const [c] = await db()<{ id: string }[]>`select id from companies where id = ${Id.parse(companyId)} and tenant_id = ${u.tenant_id}`;
    if (!c) throw new HttpError(404, "company not found");
    await db().begin(async (sql) => {
      for (const uc of USE_CASES)
        await sql`insert into company_usecases (company_id, uc_id, active, changed_by) values (${c.id}, ${uc.id}, ${active}, ${u.id})
                  on conflict (company_id, uc_id) do update set active = excluded.active, changed_by = excluded.changed_by, changed_at = now()`;
    });
    await audit(u.tenant_id, u.email, active ? "usecase.all_on" : "usecase.all_off", companyId);
    revalidatePath(`/companies/${companyId}`);
    revalidatePath("/dashboard");
    revalidatePath("/");
    return { active, recheck: await recheck(u.tenant_id, c.id, u.id) };
  });
}

export async function setCompany(companyId: string, f: { enabled: boolean; run_time: string; timezone: string; preview_only: boolean }) {
  return safe(async () => {
    const u = await requireUser("owner");
    const v = z.object({ enabled: z.boolean(), run_time: z.string().regex(/^([01]\d|2[0-3]):[0-5]\d$/), timezone: z.string().min(3).max(60),
      preview_only: z.boolean() }).parse(f);
    try { new Intl.DateTimeFormat("en", { timeZone: v.timezone }); } catch { throw new HttpError(400, "unknown time zone"); }
    await db()`update companies set enabled = ${v.enabled}, run_time = ${v.run_time}, timezone = ${v.timezone}, preview_only = ${v.preview_only}
               where id = ${Id.parse(companyId)} and tenant_id = ${u.tenant_id}`;
    await audit(u.tenant_id, u.email, "company.settings", companyId);
    revalidatePath(`/companies/${companyId}`);
    revalidatePath("/dashboard");
    revalidatePath("/");
    return v;
  });
}

/* ----------------------------------------------------------------- live views from the agent (nothing stored) */

const VIEWS = ["overview", "findings", "actions", "reports", "workspace"] as const;

export async function view(companyId: string, kind: (typeof VIEWS)[number]) {
  return safe(async () => {
    const u = await requireUser("viewer");
    if (!VIEWS.includes(kind)) throw new HttpError(400, "unknown view");
    const c = await companyFor(u.tenant_id, companyId);
    return ask<Record<string, unknown>>(u.tenant_id, c.agent_id, kind, { company_key: c.company_key });
  });
}

export async function downloadReport(companyId: string, path: string) {
  return safe(async () => {
    const u = await requireUser("viewer");
    const c = await companyFor(u.tenant_id, companyId);
    const p = z.string().min(1).max(300).refine((s) => !s.includes("..")).parse(path);
    return ask<{ name: string; b64: string }>(u.tenant_id, c.agent_id, "report_file", { company_key: c.company_key, path: p }, 30_000);
  });
}

/** Owner decision on a finding the review gate held back ("Needs your look"); applied at the next run. */
export async function decide(companyId: string, findingId: string, decision: "keep" | "drop", reason: string) {
  return safe(async () => {
    const u = await requireUser("checker");
    const v = z.object({ f: z.string().min(1).max(200), d: z.enum(["keep", "drop"]), r: z.string().trim().min(12, "Give a specific reason (12+ characters)").max(400) })
      .parse({ f: findingId, d: decision, r: reason });
    const c = await companyFor(u.tenant_id, companyId);
    const out = await ask<Record<string, unknown>>(u.tenant_id, c.agent_id, "decide", { company_key: c.company_key, finding_id: v.f, decision: v.d, reason: v.r, by: u.name });
    await audit(u.tenant_id, u.email, `review.owner_${v.d}`, v.f);
    // a decision needs no detection or review: the fast "actions" run records it and prepares the action
    return { ...out, recheck: await recheck(u.tenant_id, c.id, u.id, "actions") };
  });
}

/* ----------------------------------------------------------------- approvals: nothing is sent without one */

type Deliver = { channel: "email"; finding_id: string; to: string[]; cc: string[]; subject: string; body: string;
    step?: number | string; stage?: string; tone?: string; edited?: boolean; whatsapp?: { mobile: string; params: string[]; party: string } }
  | { channel: "whatsapp"; finding_id: string; mobile: string; params: string[]; party: string };

const Approve = z.object({
  finding_id: z.string().min(1).max(200),
  channel: z.enum(["email", "whatsapp", "tally", "followup"]),
  step: z.union([z.number().int().min(1).max(20), z.literal("escalation")]).optional(),   // follow-ups: the step being approved
  subject: z.string().max(250).optional(),
  body: z.string().max(20000).optional(),
  tally: z.object({ op: z.enum(["set_credit_limit", "reverse_voucher"]), params: z.record(z.unknown()) }).optional(),
});

/** Approve one action (first message, WhatsApp reminder, Tally entry) or one follow-up step. The agent on the PC returns
 *  the exact message; FlowIQ sends it, then the agent records what was sent, to whom and when. Nothing is sent without
 *  this approval. A follow-up or a reply starts a re-check, so the next step is worked out at once. */
export async function approve(companyId: string, input: z.infer<typeof Approve>) {
  return safe(async () => {
    const u = await requireUser("checker");
    const a = Approve.parse(input);
    const c = await companyFor(u.tenant_id, companyId);
    const sql = db();
    const [co] = await sql<{ preview_only: boolean; sender_name: string | null; sender_email: string | null; reply_to: string | null }[]>`
      select c.preview_only, t.sender_name, t.sender_email, t.reply_to from companies c join tenants t on t.id = c.tenant_id where c.id = ${c.id}`;
    if (co?.preview_only) throw new HttpError(409, "This company is in preview mode: nothing can be approved or sent.");
    if (a.channel === "tally") {
      const r = await ask(u.tenant_id, c.agent_id, "approve", { company_key: c.company_key, finding_id: a.finding_id, channel: "tally", tally: a.tally, by: u.name }, 90_000);
      await audit(u.tenant_id, u.email, "approve.tally", a.finding_id);
      return r;
    }
    const day = new Date().toISOString().slice(0, 10);
    const idem = sha256(a.channel === "followup" ? `${c.id}|${a.finding_id}|followup|${a.step ?? ""}` : `${c.id}|${a.finding_id}|${a.channel}|${day}`);
    // an email the provider bounced may be sent again (to the corrected address)
    await sql`delete from deliveries where idem_key = ${idem} and provider_status ~* '^(bounced|blocked|marked as spam|not delivered)'`;
    const claimed = await sql`insert into deliveries (idem_key, tenant_id, company_id, channel, status, finding_id, step)
                              values (${idem}, ${u.tenant_id}, ${c.id}, ${a.channel === "followup" ? "email" : a.channel}, 'sending', ${a.finding_id},
                                      ${a.channel === "followup" ? String(a.step ?? "") : "0"})
                              on conflict do nothing returning idem_key`;
    if (!claimed.length) throw new HttpError(409, a.channel === "followup" ? "This follow-up was already sent." : "This action was already approved today.");
    try {
      const { deliver } = await ask<{ deliver: Deliver }>(u.tenant_id, c.agent_id, "approve",
        { company_key: c.company_key, finding_id: a.finding_id, channel: a.channel, subject: a.subject, body: a.body, by: u.name }, 30_000);
      let res;
      let wa: { ok: boolean } | null = null;
      if (deliver.channel === "email") {
        const token = randomToken(24);
        const domain = env().BREVO_INBOUND_DOMAIN;
        if (domain) await sql`insert into reply_routes (token, tenant_id, company_id, finding_id, expires_at)
                              values (${token}, ${u.tenant_id}, ${c.id}, ${a.finding_id}, now() + interval '120 days')`;
        res = await sendEmail({ to: deliver.to, cc: deliver.cc, subject: deliver.subject, body: deliver.body, ref: token,
          senderName: co?.sender_name, senderEmail: co?.sender_email, replyTo: domain ? `reply+${token}@${domain}` : co?.reply_to });
        if (res.ok && deliver.whatsapp) wa = await sendWhatsApp({ mobile10: deliver.whatsapp.mobile, params: deliver.whatsapp.params, ref: idem.slice(0, 16) });
      } else {
        res = await sendWhatsApp({ mobile10: deliver.mobile, params: deliver.params, ref: idem.slice(0, 16) });
      }
      await sql`update deliveries set status = ${res.ok ? "sent" : "failed"}, provider_ref = ${res.ok ? res.ref : null} where idem_key = ${idem}`;
      const masked = (m: string) => `******${m.slice(-4)}`;
      await ask(u.tenant_id, c.agent_id, "mark_sent", {
        company_key: c.company_key, finding_id: a.finding_id, channel: a.channel === "followup" ? "followup" : a.channel, ok: res.ok, by: u.name,
        provider_id: res.ok ? res.ref : "", error: res.ok ? "" : res.error,
        ...(deliver.channel === "email" ? { to: deliver.to, cc: deliver.cc, subject: deliver.subject, body: deliver.body,
              step: deliver.step, stage: deliver.stage, tone: deliver.tone, edited: deliver.edited,
              ...(wa ? { whatsapp_ok: wa.ok, mobile_masked: masked(deliver.whatsapp!.mobile) } : {}) } : {}),
        ...(deliver.channel === "whatsapp" ? { party: deliver.party, mobile_masked: masked(deliver.mobile) } : {}),
      }, 20_000).catch(() => undefined);                          // the send already happened; the agent records it at the latest on retry
      await audit(u.tenant_id, u.email, `approve.${a.channel}.${res.ok ? "sent" : "failed"}`, a.finding_id);
      if (!res.ok) {
        await sql`delete from deliveries where idem_key = ${idem}`;          // a failed send may be approved again
        throw new HttpError(502, res.error);
      }
      await bump(c.id);                     // the agent works out the next follow-up step on the PC and bumps again when done
      return { sent: true, channel: a.channel, whatsapp: wa ? wa.ok : undefined, recheck: "on_pc" };
    } catch (e) {
      await sql`delete from deliveries where idem_key = ${idem} and status = 'sending'`;
      throw e;
    }
  });
}

const Team = z.array(z.object({ role: z.string().min(2).max(40), name: z.string().max(120), email: z.string().max(200) })).max(50);

/** The company's own team (name and email per role), kept on the company's PC: internal actions, copies on reminders and
 *  escalations go to these people. Changes start a re-check so drafts pick up the new addresses. */
const ReportingDate = z.union([z.enum(["sync_date", "latest_voucher", "today"]), z.string().regex(/^\d{4}-\d{2}-\d{2}$/)]);

export async function saveTeam(companyId: string, roles: z.infer<typeof Team>, reportingDate?: string) {
  return safe(async () => {
    const u = await requireUser("owner");
    const c = await companyFor(u.tenant_id, companyId);
    const r = await ask<{ saved: boolean; roles: { role: string; label: string; name: string; email: string }[] }>(u.tenant_id, c.agent_id, "team_put",
      { company_key: c.company_key, roles: Team.parse(roles), ...(reportingDate ? { reporting_date: ReportingDate.parse(reportingDate) } : {}) }, 20_000);
    await audit(u.tenant_id, u.email, "company.team", c.id);
    return { ...r, recheck: await recheck(u.tenant_id, c.id, u.id) };
  });
}

/** The owner says what a file from their folders is (confirm FlowIQ's reading, choose another type, or leave it out). Kept on
 *  the company's PC; an evidence run applies it at once (no Tally fetch). */
export async function decideDocument(companyId: string, sha: string, decision: "confirm" | "type" | "ignore", type?: string, period?: string) {
  return safe(async () => {
    const u = await requireUser("checker");
    const v = z.object({ sha: z.string().regex(/^[0-9a-f]{64}$/), d: z.enum(["confirm", "type", "ignore"]), t: z.string().max(60).optional(),
      p: z.string().regex(/^\d{4}-(0[1-9]|1[0-2])$/, "Period as YYYY-MM").optional().or(z.literal("")) }).parse({ sha, d: decision, t: type, p: period });
    const c = await companyFor(u.tenant_id, companyId);
    const out = await ask<{ saved: boolean; type: string }>(u.tenant_id, c.agent_id, "document_decide",
      { company_key: c.company_key, sha: v.sha, decision: v.d, type: v.t ?? "", period: v.p ?? "", by: u.name }, 20_000);
    await audit(u.tenant_id, u.email, `document.${v.d}`, v.sha.slice(0, 16));
    return { ...out, recheck: await recheck(u.tenant_id, c.id, u.id, "evidence") };
  });
}

/* ----------------------------------------------------------------- agents, tenant settings, users */

export async function approveDevice(code: string) {
  return safe(async () => {
    const u = await requireUser("owner");
    const clean = (code ?? "").replace(/\s+/g, "").toUpperCase();
    const formatted = clean.length === 8 && !clean.includes("-") ? `${clean.slice(0, 4)}-${clean.slice(4)}` : clean;
    const userCode = z.string().regex(/^[A-Z0-9]{4}-[A-Z0-9]{4}$/, "Enter the 8-character code shown by the agent").parse(formatted);
    const token = randomToken(32);
    return db().begin(async (sql) => {
      const [p] = await sql<{ device_code_hash: string; agent_name: string }[]>`
        select device_code_hash, agent_name from agent_pairings where user_code = ${userCode} and status = 'pending' and expires_at > now() for update`;
      if (!p) throw new HttpError(404, "That code is not valid or has expired. Start pairing again in the agent.");
      const [a] = await sql<{ id: string }[]>`insert into agents (tenant_id, name, token_hash) values (${u.tenant_id}, ${p.agent_name}, ${sha256(token)}) returning id`;
      await sql`update agent_pairings set status = 'approved', tenant_id = ${u.tenant_id}, approved_by = ${u.id}, agent_id = ${a!.id},
                token_enc = ${seal(token)} where device_code_hash = ${p.device_code_hash}`;
      await sql`insert into audit_events (tenant_id, actor, event, ref) values (${u.tenant_id}, ${u.email}, 'agent.paired', ${a!.id})`;
      return { agent: p.agent_name };
    });
  });
}

export async function revokeAgent(agentId: string) {
  return safe(async () => {
    const u = await requireUser("owner");
    await db()`update agents set revoked_at = now() where id = ${Id.parse(agentId)} and tenant_id = ${u.tenant_id}`;
    await db()`update jobs set status = 'cancelled', key_enc = null where agent_id = ${agentId} and tenant_id = ${u.tenant_id}
               and status in ('queued','running','engine_ready','processing','results_ready','storing')`;
    await audit(u.tenant_id, u.email, "agent.revoked", agentId);
    revalidatePath("/connections");
    return { revoked: true };
  });
}

export async function saveTenant(f: { review_min_confidence: number; review_drop_amount: number; sender_name: string; sender_email: string; reply_to: string }) {
  return safe(async () => {
    const u = await requireUser("owner");
    const opt = z.union([z.literal(""), z.string().email()]);
    const v = z.object({ review_min_confidence: z.number().min(0.5).max(0.99), review_drop_amount: z.number().min(0).max(1e10),
      sender_name: z.string().max(80), sender_email: opt, reply_to: opt }).parse(f);
    await db()`update tenants set review_min_confidence = ${v.review_min_confidence}, review_drop_amount = ${v.review_drop_amount},
               sender_name = ${v.sender_name || null}, sender_email = ${v.sender_email || null}, reply_to = ${v.reply_to || null}
               where id = ${u.tenant_id}`;
    await audit(u.tenant_id, u.email, "tenant.settings");
    revalidatePath("/settings");
    return v;
  });
}

export async function addUser(f: { email: string; name: string; role: "checker" | "maker" | "viewer"; password: string }) {
  return safe(async () => {
    const u = await requireUser("owner");
    const v = z.object({ email: z.string().trim().toLowerCase().email(), name: z.string().trim().min(2).max(120),
      role: z.enum(["checker", "maker", "viewer"]), password: z.string().min(12, "Temporary password: 12+ characters").max(200) }).parse(f);
    try {
      await db()`insert into users (tenant_id, email, name, password_hash, role) values (${u.tenant_id}, ${v.email}, ${v.name}, ${await hashPassword(v.password)}, ${v.role})`;
    } catch {
      throw new HttpError(409, "A user with this email already exists.");
    }
    await audit(u.tenant_id, u.email, "user.added", v.email);
    revalidatePath("/settings");
    return { added: v.email };
  });
}

export async function removeUser(userId: string) {
  return safe(async () => {
    const u = await requireUser("owner");
    if (userId === u.id) throw new HttpError(400, "You cannot remove yourself.");
    await db()`delete from users where id = ${Id.parse(userId)} and tenant_id = ${u.tenant_id} and role <> 'owner'`;
    await audit(u.tenant_id, u.email, "user.removed", userId);
    revalidatePath("/settings");
    return { removed: true };
  });
}

/* ----------------------------------------------------------------- company rules (each company's own; kept on the PC) */

export type RuleRow = { path: string; area: string; use_case: string | null; name: string; rule: string; meaning: string; unit: string;
  why: string; where: string; how: string; status: string; kind: "bool" | "number" | "days" | "list" | "json" | "text" | "ledgers";
  current: string; default: string; changed: boolean };
export type RuleSuggestion = { path: string; use_case: string; value: unknown; show: string; was?: string;
  class: "proposed" | "review" | "optional" | "not_applicable"; why: string; effect: string; cleared_items?: string[]; new_items?: string[] };
export type RuleChange = { path: string; value?: string; raw?: boolean; reset?: boolean };
type RulesFile = { rules_yaml: string; sha: string; profile: { profiled_at?: string; use_cases: Record<string, unknown> } | null };

const RuleChanges = z.array(z.object({ path: z.string().min(3).max(200).regex(/^[A-Za-z0-9_.]+$/), value: z.string().max(4000).optional(),
  raw: z.boolean().optional(), reset: z.boolean().optional() })).min(1).max(500);

async function rulesEngine<T>(body: Record<string, unknown>): Promise<T> {
  const r = await callEngine<T>("/v1/rules", body, 100_000);
  if (!r.ok) throw new HttpError(r.status === 422 ? 422 : 502, r.status === 422 ? r.error : "The FlowIQ engine could not read the rules right now.");
  return r.data;
}

/** The rules in force for this company (global default + this company's own value), and the company profile's suggestions. */
export async function getRules(companyId: string) {
  return safe(async () => {
    const u = await requireUser("viewer");
    const c = await companyFor(u.tenant_id, companyId);
    const f = await ask<RulesFile>(u.tenant_id, c.agent_id, "rules_get", { company_key: c.company_key });
    const v = await rulesEngine<{ rows: RuleRow[]; suggestions: RuleSuggestion[] }>(
      { cmd: "view", company_key: c.company_key, rules_yaml: f.rules_yaml, profile: f.profile });
    return { ...v, sha: f.sha, profiled_at: f.profile?.profiled_at ?? null, can_edit: u.role === "owner" };
  });
}

/** Validate and save changes to this company's own rules. Nothing is saved if any value is invalid. Other companies are never affected. */
export async function saveRules(companyId: string, sha: string, changes: RuleChange[]) {
  return safe(async () => {
    const u = await requireUser("owner");
    const ch = RuleChanges.parse(changes);
    const c = await companyFor(u.tenant_id, companyId);
    const f = await ask<RulesFile>(u.tenant_id, c.agent_id, "rules_get", { company_key: c.company_key });
    if (f.sha !== z.string().length(64).parse(sha)) throw new HttpError(409, "These rules were changed since you opened them. Reload and try again.");
    const res = await rulesEngine<{ rules_yaml: string | null; changes: { path: string; old: string; new: string }[]; errors: { path: string; error: string }[] }>(
      { cmd: "apply", company_key: c.company_key, rules_yaml: f.rules_yaml, profile: f.profile, changes: ch });
    if (res.errors.length || !res.rules_yaml) return { saved: false, changes: res.changes, errors: res.errors };
    if (!res.changes.length) return { saved: false, changes: [], errors: [], note: "Nothing changed." };
    await ask(u.tenant_id, c.agent_id, "rules_put",
      { company_key: c.company_key, rules_yaml: res.rules_yaml, base_sha: f.sha, changes: res.changes, by: u.name });
    await audit(u.tenant_id, u.email, "rules.updated", `${companyId}:${res.changes.map((x) => x.path).join(",").slice(0, 400)}`);
    revalidatePath(`/companies/${companyId}`);
    revalidatePath("/dashboard");
    revalidatePath("/");
    return { saved: true, changes: res.changes, errors: [] as { path: string; error: string }[], recheck: await recheck(u.tenant_id, c.id, u.id) };
  });
}

/** This company's rules as the Excel sheet (RULES_INPUT), for review or sharing. */
export async function exportRules(companyId: string) {
  return safe(async () => {
    const u = await requireUser("viewer");
    const c = await companyFor(u.tenant_id, companyId);
    const f = await ask<RulesFile>(u.tenant_id, c.agent_id, "rules_get", { company_key: c.company_key });
    return rulesEngine<{ name: string; b64: string }>({ cmd: "export", company_key: c.company_key, rules_yaml: f.rules_yaml });
  });
}
