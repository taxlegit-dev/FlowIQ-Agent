import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { db } from "@/lib/db";
import { json, readJson, route } from "@/lib/http";
import { USE_CASES } from "@/lib/catalogue";

const Body = z.object({
  version: z.string().max(20),
  os: z.string().max(80),
  tally: z.object({
    configured: z.boolean(), mode: z.enum(["local", "server"]).nullable(), host: z.string().max(253).nullable(),
    port: z.number().int().min(1).max(65535).nullable(), ok: z.boolean(), code: z.string().max(40).nullable().optional(),
    message: z.string().max(400).nullable().optional(), open_companies: z.array(z.string().max(200)).max(200),
    checked_at: z.string().max(40).nullable().optional(),
  }),
  companies: z.array(z.object({ tally_name: z.string().min(1).max(200), company_key: z.string().regex(/^[A-Za-z0-9._-]{1,80}$/), tally_write: z.boolean() })).max(200),
  sources: z.array(z.object({ company_key: z.string().max(80), kind: z.literal("folder"), label: z.string().max(40) })).max(500),
});

/** The agent reports its version, Tally connection status and the companies the user selected on the PC. */
export const POST = route(async (req: Request) => {
  const agent = await authAgent(req);
  const b = Body.parse(await readJson(req, 200_000));
  const warnings: string[] = [];
  await db().begin(async (sql) => {
    await sql`update agents set version = ${b.version}, os = ${b.os}, tally = ${sql.json(b.tally)} where id = ${agent.id}`;
    const keys = b.companies.map((c) => c.company_key);
    for (const c of b.companies) {
      const [ex] = await sql<{ id: string }[]>`select id from companies where tenant_id = ${agent.tenant_id} and company_key = ${c.company_key}`;
      if (ex) {
        await sql`update companies set agent_id = ${agent.id}, tally_name = ${c.tally_name}, tally_write = ${c.tally_write} where id = ${ex.id}`;
        continue;
      }
      const [n] = await sql<{ id: string }[]>`insert into companies (tenant_id, agent_id, tally_name, company_key, tally_write)
        values (${agent.tenant_id}, ${agent.id}, ${c.tally_name}, ${c.company_key}, ${c.tally_write}) returning id`;
      for (const u of USE_CASES) await sql`insert into company_usecases (company_id, uc_id, active) values (${n!.id}, ${u.id}, ${u.defaultOn})`;
    }
    await sql`update companies set agent_id = null where agent_id = ${agent.id} and tenant_id = ${agent.tenant_id}
              and not (company_key = any(${keys}))`;
    await sql`delete from sources where tenant_id = ${agent.tenant_id} and company_id in
              (select id from companies where agent_id = ${agent.id})`;
    for (const s of b.sources) {
      await sql`insert into sources (tenant_id, company_id, kind, label)
                select ${agent.tenant_id}, id, ${s.kind}, ${s.label} from companies where tenant_id = ${agent.tenant_id} and company_key = ${s.company_key}
                on conflict do nothing`;
    }
  });
  return json({ ok: true, warnings });
});
