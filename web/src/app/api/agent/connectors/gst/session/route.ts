import { z } from "zod";
import { authAgent } from "@/lib/agent-auth";
import { audit } from "@/lib/audit";
import { gstSession } from "@/lib/connectors";
import { GSTIN_RE } from "@/lib/connectors/gst";
import { json, rateLimit, readJson, route } from "@/lib/http";

const Body = z.object({ gstin: z.string().trim().toUpperCase().regex(GSTIN_RE), username: z.string().trim().min(3).max(60),
                        otp: z.string().trim().regex(/^\d{4,8}$/, "Enter the OTP the GST Portal sent"), ref: z.string().max(200).default("") });

/** Step 2: the OTP opens the taxpayer's session, handed to the agent (kept on its PC, not here). */
export const POST = route(async (req: Request) => {
  const agent = await authAgent(req);
  const b = Body.parse(await readJson(req, 2_000));
  await rateLimit(`gstotp:${agent.id}`, 10, 3600);
  const r = await gstSession(b.gstin, b.username, b.otp, b.ref);
  await audit(agent.tenant_id, `agent:${agent.name}`, "connector.gst_session_opened", b.gstin.slice(0, 2) + "…");
  return json(r);
});
