import { cronAuth } from "@/lib/cron";
import { json, route } from "@/lib/http";
import { sweep } from "@/lib/jobs";

export const maxDuration = 300;

export const GET = route(async (req: Request) => {
  cronAuth(req);
  return json(await sweep());
});
