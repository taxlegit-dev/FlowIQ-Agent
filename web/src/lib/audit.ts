import "server-only";
import { db } from "./db";

/** Who did what, when. Never message text, amounts or party names. */
export async function audit(tenantId: string, actor: string, event: string, ref?: string) {
  await db()`insert into audit_events (tenant_id, actor, event, ref) values (${tenantId}, ${actor.slice(0, 120)}, ${event}, ${ref ?? null})`;
}
