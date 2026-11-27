import "server-only";
import { db } from "./db";
import { seal, unseal } from "./crypto";
import { HttpError } from "./http";

type Reply = { ok: boolean; data?: unknown; error?: string };

/** Ask the company's agent for data or an action and wait for its answer. The request and answer are encrypted while
 *  briefly in the database and deleted as soon as they are read. Nothing is kept. */
export async function ask<T>(tenantId: string, agentId: string, kind: string, params: Record<string, unknown>, waitMs = 20_000): Promise<T> {
  const sql = db();
  const [r] = await sql<{ id: string }[]>`
    insert into relay_requests (tenant_id, agent_id, kind, params_enc, expires_at)
    values (${tenantId}, ${agentId}, ${kind}, ${seal(JSON.stringify(params))}, now() + make_interval(secs => ${Math.ceil(waitMs / 1000) + 5}))
    returning id`;
  const id = r!.id;
  const until = Date.now() + waitMs;
  try {
    while (Date.now() < until) {
      await new Promise((res) => setTimeout(res, 200));
      const [row] = await sql<{ response_enc: string | null }[]>`select response_enc from relay_requests where id = ${id} and status = 'done'`;
      if (row?.response_enc) {
        const reply = JSON.parse(unseal(row.response_enc)) as Reply;
        if (!reply.ok) throw new HttpError(422, reply.error ?? "the agent could not complete this");
        return reply.data as T;
      }
    }
    throw new HttpError(504, "The FlowIQ agent on the PC did not answer. Check that the PC is on and the agent is running.");
  } finally {
    await sql`delete from relay_requests where id = ${id}`;
  }
}

/** Fire-and-forget request the agent handles when it is next online (kept up to 7 days, encrypted). */
export async function post(tenantId: string, agentId: string, kind: string, params: Record<string, unknown>) {
  await db()`insert into relay_requests (tenant_id, agent_id, kind, params_enc, expires_at)
             values (${tenantId}, ${agentId}, ${kind}, ${seal(JSON.stringify(params))}, now() + interval '7 days')`;
}
