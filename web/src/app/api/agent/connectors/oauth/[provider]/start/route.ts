import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { audit } from "@/lib/audit";
import { startSignin } from "@/lib/connectors";
import { json, rateLimit, readJson, route } from "@/lib/http";

const Body = z.object({ company_key: z.string().regex(/^[A-Za-z0-9._-]{1,80}$/) });

/** "Sign in with FlowIQ" from the agent's Connections page: the platform's consent page (opened in the browser on the client's
 *  PC - the seller signs in there, never here) and the one-time state the agent collects the sign-in with. */
export const POST = route(async (req: Request, ctx: { params: Promise<{ provider: string }> }) => {
  const agent = await authAgent(req);
  const { provider } = await ctx.params;
  const b = Body.parse(await readJson(req, 2_000));
  await rateLimit(`cxstart:${agent.id}`, 30, 3600);
  const r = await startSignin(agent, b.company_key, provider);
  await audit(agent.tenant_id, `agent:${agent.name}`, "connector.signin_started", `${b.company_key}:${provider}`);
  return json(r);
});
