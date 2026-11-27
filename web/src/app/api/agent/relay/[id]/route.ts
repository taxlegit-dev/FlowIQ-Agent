import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { db } from "@/lib/db";
import { seal } from "@/lib/crypto";
import { json, readJson, route } from "@/lib/http";

const Body = z.object({ ok: z.boolean(), data: z.unknown().optional(), error: z.string().max(500).optional() });

export const POST = route(async (req: Request, ctx: { params: Promise<{ id: string }> }) => {
  const agent = await authAgent(req);
  const { id } = await ctx.params;
  z.string().uuid().parse(id);
  const body = Body.parse(await readJson(req, 4_400_000));
  const r = await db()`update relay_requests set status = 'done', response_enc = ${seal(JSON.stringify(body))}
                       where id = ${id} and agent_id = ${agent.id} and status = 'taken' returning id`;
  return json({ ok: r.length > 0 });
});
