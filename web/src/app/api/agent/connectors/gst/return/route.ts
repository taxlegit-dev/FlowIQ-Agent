import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { gstReturn } from "@/lib/connectors";
import { json, rateLimit, readJson, route } from "@/lib/http";

export const maxDuration = 120;

const Body = z.object({
  secret: z.string().min(10).max(8_000),                         // the taxpayer's session, kept on the agent's PC
  return: z.enum(["gstr2b", "gstr1", "gstr3b"]),
  period: z.string().regex(/^(0[1-9]|1[0-2])20\d\d$/),          // MMYYYY, as the portal writes it
});

/** The agent asks for one GST return of one month with its session; FlowIQ's GSP keys sign the call and the answer goes
 *  straight back. Nothing of the session or the return is stored or logged here. */
export const POST = route(async (req: Request) => {
  const agent = await authAgent(req);
  const b = Body.parse(await readJson(req, 10_000));
  await rateLimit(`gst:${agent.id}`, 120, 3600);
  return json({ data: await gstReturn(b.secret, b.return, b.period) });
});
