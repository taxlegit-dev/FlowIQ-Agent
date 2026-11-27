import { after } from "next/server";
import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { json, readJson, route } from "@/lib/http";
import { advance, agentEvent } from "@/lib/jobs";

export const maxDuration = 300;            // the engine run continues after the response (see after())

const Body = z.object({ event: z.enum(["started", "synced", "uploaded", "stored", "failed"]) }).passthrough();

export const POST = route(async (req: Request, ctx: { params: Promise<{ id: string }> }) => {
  const agent = await authAgent(req);
  const { id } = await ctx.params;
  z.string().uuid().parse(id);
  const { event, ...info } = Body.parse(await readJson(req, 20_000));
  const startEngine = await agentEvent(agent, id, event, info);
  if (startEngine) after(() => advance(id));
  return json({ ok: true });
});
