import "server-only";
import { db } from "../db";
import { randomToken, seal, sha256, unseal } from "../crypto";
import { env } from "../env";
import { HttpError } from "../http";
import { AMAZON, amazonAdapter } from "./amazon";
import { FLIPKART, flipkartAdapter } from "./flipkart";
import { GST, gstAdapter } from "./gst";
import { ZOHO_CRM, zohoCrmAdapter } from "./zoho_crm";
import { type ConnectorDef, type OAuthAdapter, type OtpAdapter, ConnectorError } from "./types";

/** Every connector FlowIQ offers, in the order shown. Adding one = its file in this folder + one line here.
 *
 *  Connections are made and kept by the FlowIQ agent on the client's PC (FlowIQ Agent > Connections): the sign-in is encrypted
 *  there and the platform's data is fetched there. This server never stores a sign-in. It does only what needs FlowIQ's own app
 *  keys, for an agent that chose "Sign in with FlowIQ": it starts the platform's consent page, swaps the returned code for the
 *  sign-in and hands it to that agent once, renews an access token from the sign-in the agent sends, and signs GST Suvidha
 *  Provider calls. Each answer goes straight back to the agent. The agent reports each connection's status (no secret) for the
 *  web app's Connections page. */
export const CONNECTORS: { def: ConnectorDef; adapter: OAuthAdapter | OtpAdapter }[] = [
  { def: AMAZON, adapter: amazonAdapter },
  { def: FLIPKART, adapter: flipkartAdapter },
  { def: GST, adapter: gstAdapter },
  { def: ZOHO_CRM, adapter: zohoCrmAdapter },
];

export const connector = (id: string) => {
  const c = CONNECTORS.find((x) => x.def.id === id);
  if (!c) throw new HttpError(404, "unknown connector");
  return c;
};

export const oauth = (id: string) => {
  const c = connector(id);
  if (c.adapter.kind !== "oauth") throw new HttpError(400, "this connector signs in with an OTP");
  if (!c.adapter.configured()) throw new HttpError(409, `Sign in with FlowIQ is not set up for ${c.def.short} on this FlowIQ server yet - use your own app`);
  return { def: c.def, adapter: c.adapter };
};

export const gsp = () => {
  if (!gstAdapter.configured()) throw new HttpError(409, "No GST Suvidha Provider is set up on this FlowIQ server yet - use your own GSP account");
  return gstAdapter;
};

export const redirectUri = (id: string) => `${env().APP_URL}/api/connectors/${id}/callback`;

type Agent = { id: string; tenant_id: string };

async function companyOf(agent: Agent, companyKey: string) {
  const [c] = await db()<{ id: string }[]>`select id from companies where tenant_id = ${agent.tenant_id} and company_key = ${companyKey}`;
  if (!c) throw new HttpError(404, "This company is not set up in FlowIQ yet - save it in the agent's step 2 first");
  return c.id;
}

/* ------------------------------------------------------------------ "Sign in with FlowIQ" (Amazon, Flipkart, Zoho CRM): agent-started */
/** The platform's consent page for this agent's company, and the one-time state the agent collects the sign-in with. */
export async function startSignin(agent: Agent, companyKey: string, provider: string) {
  const { adapter } = oauth(provider);
  await companyOf(agent, companyKey);
  const state = randomToken(24);
  await db()`insert into connector_signins (state_hash, tenant_id, agent_id, company_key, provider, expires_at)
             values (${sha256(state)}, ${agent.tenant_id}, ${agent.id}, ${companyKey}, ${provider}, now() + interval '15 minutes')`;
  return { authorize_url: adapter.authorizeUrl(state, redirectUri(provider)), state, expires_in: 900 };
}

/** The platform sends the seller back here: the code is swapped for the sign-in, which waits (sealed) for the agent. */
export async function completeSignin(provider: string, params: URLSearchParams) {
  const state = params.get("state") ?? "";
  const [row] = await db()<{ tenant_id: string; company_key: string }[]>`
    select tenant_id, company_key from connector_signins
    where state_hash = ${sha256(state)} and provider = ${provider} and status = 'waiting' and expires_at > now()`;
  if (!row) throw new HttpError(400, "This sign-in link has expired - start it again in the FlowIQ agent");
  const { adapter, def } = oauth(provider);
  try {
    if (params.get("error")) throw new ConnectorError(`${def.short} sign-in was not completed`);
    const g = await adapter.exchange(params, redirectUri(provider));
    const grant = seal(JSON.stringify({ secret: g.secret, account_label: g.accountLabel.slice(0, 80), options: g.options }));
    await db()`update connector_signins set status = 'ready', grant_enc = ${grant}, expires_at = now() + interval '10 minutes'
               where state_hash = ${sha256(state)}`;
    return row;
  } catch (e) {
    const msg = e instanceof ConnectorError || e instanceof HttpError ? e.message : "The connection could not be completed";
    await db()`update connector_signins set status = 'failed', error = ${msg.slice(0, 200)} where state_hash = ${sha256(state)}`;
    throw e;
  }
}

/** The agent collects the sign-in: handed over once, then deleted here. */
export async function pickupSignin(agent: Agent, provider: string, state: string) {
  const sql = db();
  const [r] = await sql<{ status: string; grant_enc: string | null; error: string | null }[]>`
    select status, grant_enc, error from connector_signins
    where state_hash = ${sha256(state)} and provider = ${provider} and agent_id = ${agent.id} and expires_at > now()`;
  if (!r) throw new HttpError(410, "This sign-in has expired - start it again");
  if (r.status === "waiting") return { status: "waiting" as const };
  await sql`delete from connector_signins where state_hash = ${sha256(state)} and agent_id = ${agent.id}`;
  if (r.status === "failed" || !r.grant_enc) return { status: "failed" as const, error: r.error ?? "The sign-in was not completed" };
  return { status: "ready" as const, ...(JSON.parse(unseal(r.grant_enc)) as { secret: string; account_label: string; options: Record<string, unknown> }) };
}

/** A fresh access token from the sign-in the agent sends (signed with FlowIQ's app keys; nothing kept). */
export async function renewToken(provider: string, secret: string) {
  const { adapter } = oauth(provider);
  try {
    const a = await adapter.refresh(secret);
    return { access_token: a.token, expires_in: Math.max(60, Math.round((a.expiresAt.getTime() - Date.now()) / 1000)), secret: a.secret };
  } catch (e) {
    if (e instanceof ConnectorError && (e.status === 400 || e.status === 401))
      throw new HttpError(401, "The platform no longer accepts this sign-in - sign in again");
    throw new HttpError(502, e instanceof ConnectorError ? e.message : "the platform could not be reached");
  }
}

/* ------------------------------------------------------------------ GST Portal through FlowIQ's GSP: pass-through only */
const gspError = (e: unknown, fallback: string) => {
  if (e instanceof HttpError) return e;
  if (e instanceof ConnectorError) return new HttpError(e.status === 401 || e.status === 403 ? 412 : e.status >= 400 && e.status < 500 ? 400 : 502, e.message);
  return new HttpError(502, fallback);
};

export async function gstOtp(gstin: string, username: string) {
  try {
    return await gsp().requestOtp({ gstin, username });
  } catch (e) {
    throw gspError(e, "the GST provider could not be reached");
  }
}

/** The session the OTP opens is handed to the agent (kept on its PC); it sends it back with each return it asks for. */
export async function gstSession(gstin: string, username: string, otp: string, ref: string) {
  try {
    const g = await gsp().verifyOtp({ gstin, username, otp, ref });
    return { secret: g.secret, account_label: g.accountLabel, options: g.options };
  } catch (e) {
    throw gspError(e, "the GST provider could not be reached");
  }
}

export async function gstReturn(secret: string, kind: "gstr2b" | "gstr1" | "gstr3b", period: string) {
  try {
    return await gsp().fetchReturn(secret, kind, period);
  } catch (e) {
    if (e instanceof ConnectorError && (e.status === 401 || e.status === 403)) throw new HttpError(412, "The GST Portal session has ended - verify a new OTP");
    throw gspError(e, "the GST provider could not be reached");
  }
}

/* ------------------------------------------------------------------ status reported by the agent (no secret) */
export type AgentConnection = { provider: string; mode: "flowiq" | "own"; status: "connected" | "error" | "expired"; account_label?: string | null;
  options?: Record<string, unknown>; connected_at?: string | null; last_fetch_at?: string | null; last_files?: number | null; last_error?: string | null };

const ts = (v?: string | null) => (v && !Number.isNaN(Date.parse(v)) ? new Date(v) : null);

/** The company's connections as the agent has them now: upserted, and the ones no longer on the PC removed. */
export async function recordAgentConnections(agent: Agent, companyKey: string, list: AgentConnection[]) {
  const sql = db();
  const [c] = await sql<{ id: string }[]>`select id from companies where tenant_id = ${agent.tenant_id} and company_key = ${companyKey}`;
  if (!c) return;
  const known = list.filter((x) => CONNECTORS.some((k) => k.def.id === x.provider));
  for (const x of known) {
    const opts = Object.fromEntries(Object.entries(x.options ?? {}).filter(([k]) => !/secret|token|password/i.test(k)).slice(0, 10));
    await sql`insert into connections (tenant_id, company_id, provider, status, mode, account_label, options, agent_id, last_fetch_at, last_files, last_error, connected_at, updated_at)
      values (${agent.tenant_id}, ${c.id}, ${x.provider}, ${x.status}, ${x.mode}, ${(x.account_label ?? "").slice(0, 80)}, ${sql.json(opts as never)}, ${agent.id},
              ${ts(x.last_fetch_at)}, ${x.last_files ?? 0}, ${x.last_error ? x.last_error.slice(0, 300) : null}, ${ts(x.connected_at)}, now())
      on conflict (company_id, provider) do update set status = excluded.status, mode = excluded.mode, account_label = excluded.account_label,
        options = excluded.options, agent_id = excluded.agent_id, last_fetch_at = excluded.last_fetch_at, last_files = excluded.last_files,
        last_error = excluded.last_error, connected_at = excluded.connected_at, updated_at = now()`;
    await sql`update connection_suggestions set dismissed_at = null where company_id = ${c.id} and provider = ${x.provider} and ${x.status} <> 'connected'`;
  }
  await sql`delete from connections where company_id = ${c.id} and not (provider = any(${known.map((x) => x.provider)}))`;
}

/* ------------------------------------------------------------------ suggestions (from the engine's run summary: counts only) */
export type Suggestion = { connector: string; strength: string; vouchers: number; months_without_gstr2b: number; use_cases: string[]; blocked_use_cases: string[] };

/** The engine's suggestions after a full run (counts only). Not suggested any more = removed; a dismissal is kept. */
export async function saveSuggestions(tenantId: string, companyId: string, list: Suggestion[]) {
  const sql = db();
  const ok = list.filter((s) => CONNECTORS.some((c) => c.def.id === s.connector) && ["recommended", "optional"].includes(s.strength));
  for (const s of ok) {
    await sql`insert into connection_suggestions (company_id, tenant_id, provider, strength, vouchers, months_without_gstr2b, use_cases, blocked_use_cases)
      values (${companyId}, ${tenantId}, ${s.connector}, ${s.strength}, ${s.vouchers | 0}, ${s.months_without_gstr2b | 0}, ${s.use_cases.slice(0, 20)}, ${s.blocked_use_cases.slice(0, 20)})
      on conflict (company_id, provider) do update set
        dismissed_at = case when connection_suggestions.strength <> excluded.strength then null else connection_suggestions.dismissed_at end,
        strength = excluded.strength, vouchers = excluded.vouchers, months_without_gstr2b = excluded.months_without_gstr2b,
        use_cases = excluded.use_cases, blocked_use_cases = excluded.blocked_use_cases, last_seen_at = now()`;
  }
  await sql`delete from connection_suggestions where company_id = ${companyId} and not (provider = any(${ok.map((s) => s.connector)}))`;
}

/** The sentence shown with a suggestion, from its counts (the figures behind it stay on the client's PC). */
export function suggestionText(s: { provider: string; strength: string; vouchers: number; months_without_gstr2b: number }) {
  const c = CONNECTORS.find((x) => x.def.id === s.provider);
  if (!c) return "";
  const head = s.provider === "gst_portal"
    ? `${s.vouchers} purchase entries in the last 3 months carry input GST, and FlowIQ has no GSTR-2B for ${s.months_without_gstr2b} of the last 3 months.`
    : `${s.vouchers} entries in Tally involve ${c.def.short}.`;
  const tail = s.strength === "optional" ? ` Its reports already come in through a folder; connecting saves the monthly download.` : ` ${c.def.benefit}`;
  return head + tail;
}
