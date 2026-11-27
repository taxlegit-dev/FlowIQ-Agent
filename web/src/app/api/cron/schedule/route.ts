import { cronAuth } from "@/lib/cron";
import { json, route } from "@/lib/http";
import { schedule } from "@/lib/jobs";

export const GET = route(async (req: Request) => {
  cronAuth(req);
  return json(await schedule());
});
