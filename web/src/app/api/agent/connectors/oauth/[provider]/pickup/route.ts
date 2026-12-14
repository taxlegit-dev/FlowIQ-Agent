import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { audit } from "@/lib/audit";
import { pickupSignin } from "@/lib/connectors";
import { json, readJson, route } from "@/lib/http";

const Body = z.object({ state: z.string().min(20).max(100) });

/** The agent collects a finished sign-in (only the agent that started it; once - it is deleted here as it is handed over). */
export const POST = route(async (req: Request, ctx: { params: Promise<{ provider: string }> }) => {
  const agent = await authAgent(req);
  const { provider } = await ctx.params;
  const b = Body.parse(await readJson(req, 2_000));
  const r = await pickupSignin(agent, provider, b.state);
  if (r.status === "ready") await audit(agent.tenant_id, `agent:${agent.name}`, "connector.signin_collected", provider);
  return json(r);
});
