import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { recordAgentConnections } from "@/lib/connectors";
import { json, readJson, route } from "@/lib/http";

const T = z.string().max(40).nullish();
const Body = z.object({
  company_key: z.string().regex(/^[A-Za-z0-9._-]{1,80}$/),
  connections: z.array(z.object({
    provider: z.string().regex(/^[a-z][a-z0-9_]{1,30}$/), mode: z.enum(["flowiq", "own"]), status: z.enum(["connected", "error", "expired"]),
    account_label: z.string().max(120).nullish(), options: z.record(z.string(), z.unknown()).optional(), connected_at: T, last_fetch_at: T,
    last_files: z.number().int().min(0).max(1_000_000).nullish(), last_error: z.string().max(400).nullish(),
  })).max(20),
});

/** The company's connections as the agent keeps them on the PC (status only: no sign-in, no data), for the Connections page. */
export const POST = route(async (req: Request) => {
  const agent = await authAgent(req);
  const b = Body.parse(await readJson(req, 50_000));
  await recordAgentConnections(agent, b.company_key, b.connections);
  return json({ ok: true });
});
