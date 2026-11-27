import { authAgent } from "@/lib/agent-auth";
import { json, route } from "@/lib/http";
import { claimNext } from "@/lib/jobs";

export const POST = route(async (req: Request) => {
  const agent = await authAgent(req);
  return json({ job: await claimNext(agent) });
});
