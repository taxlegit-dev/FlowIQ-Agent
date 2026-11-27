import "server-only";
import { db } from "./db";
import { sha256 } from "./crypto";
import { HttpError } from "./http";

export type AgentCtx = { id: string; tenant_id: string; name: string };

/** Bearer token -> agent. Tokens are stored only as SHA-256 hashes; revoked agents are rejected. */
export async function authAgent(req: Request): Promise<AgentCtx> {
  const h = req.headers.get("authorization") ?? "";
  const token = h.startsWith("Bearer ") ? h.slice(7).trim() : "";
  if (token.length < 40) throw new HttpError(401, "agent not authorised");
  const [a] = await db()<AgentCtx[]>`
    update agents set last_seen_at = now()
    where token_hash = ${sha256(token)} and revoked_at is null
    returning id, tenant_id, name`;
  if (!a) throw new HttpError(401, "agent not authorised");
  return a;
}
