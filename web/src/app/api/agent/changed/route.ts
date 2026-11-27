import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { db } from "@/lib/db";
import { json, readJson, route } from "@/lib/http";

const Body = z.object({ company_key: z.string().min(1).max(80), what: z.string().max(40).optional() });

/** The agent finished a quick update on the PC (a send, a reply, a delivery status, a decision): open dashboards of that
 *  company reload it. Carries the company key only - no company data. */
export const POST = route(async (req: Request) => {
  const agent = await authAgent(req);
  const b = Body.parse(await readJson(req, 4_000));
  await db()`update companies set change_seq = change_seq + 1
             where agent_id = ${agent.id} and tenant_id = ${agent.tenant_id} and company_key = ${b.company_key}`;
  return json({ ok: true });
});
