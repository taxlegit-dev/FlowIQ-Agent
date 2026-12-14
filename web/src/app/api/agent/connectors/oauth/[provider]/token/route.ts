import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { renewToken } from "@/lib/connectors";
import { json, rateLimit, readJson, route } from "@/lib/http";

const Body = z.object({ secret: z.string().min(10).max(8_000) });

/** A fresh access token for a sign-in the agent keeps on its PC. FlowIQ's app keys sign the renewal; nothing is stored or logged. */
export const POST = route(async (req: Request, ctx: { params: Promise<{ provider: string }> }) => {
  const agent = await authAgent(req);
  const { provider } = await ctx.params;
  const b = Body.parse(await readJson(req, 10_000));
  await rateLimit(`cxtoken:${agent.id}`, 240, 3600);
  return json(await renewToken(provider, b.secret));
});
