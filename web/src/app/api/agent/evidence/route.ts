import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { db } from "@/lib/db";
import { json, readJson, route } from "@/lib/http";
import { requestRecheck } from "@/lib/jobs";

const Body = z.object({ company_key: z.string().min(1).max(80) });

/** The agent saw new, edited or deleted files in a folder the owner authorised for this company: read them now (an evidence
 *  run - the files are copied and classified, the affected checks redone; no Tally fetch, no reports). If a run is in
 *  progress, a re-check follows it. Carries the company key only - no file names, no company data. */
export const POST = route(async (req: Request) => {
  const agent = await authAgent(req);
  const b = Body.parse(await readJson(req, 2_000));
  const [c] = await db()<{ id: string; enabled: boolean }[]>`
    select id, enabled from companies where agent_id = ${agent.id} and tenant_id = ${agent.tenant_id} and company_key = ${b.company_key}`;
  if (!c || !c.enabled) return json({ ok: false, reason: c ? "company switched off" : "unknown company" });
  return json({ ok: true, ...(await requestRecheck(agent.tenant_id, c.id, undefined, "evidence")) });
});
