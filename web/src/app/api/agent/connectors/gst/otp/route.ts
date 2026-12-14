import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { gstOtp } from "@/lib/connectors";
import { GSTIN_RE } from "@/lib/connectors/gst";
import { json, rateLimit, readJson, route } from "@/lib/http";

const Body = z.object({ gstin: z.string().trim().toUpperCase().regex(GSTIN_RE, "Enter the 15-character GSTIN"),
                        username: z.string().trim().min(3).max(60) });

/** GST Portal through FlowIQ's GSP, step 1 (from the agent's Connections page): the portal sends the taxpayer an OTP. */
export const POST = route(async (req: Request) => {
  const agent = await authAgent(req);
  const b = Body.parse(await readJson(req, 2_000));
  await rateLimit(`gstotp:${agent.id}`, 10, 3600);
  return json(await gstOtp(b.gstin, b.username));
});
