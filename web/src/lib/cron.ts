import "server-only";
import { timingSafeEqual } from "node:crypto";
import { env } from "./env";
import { HttpError } from "./http";

/** Vercel Cron sends "Authorization: Bearer <CRON_SECRET>". */
export function cronAuth(req: Request) {
  const got = Buffer.from(req.headers.get("authorization") ?? "");
  const want = Buffer.from(`Bearer ${env().CRON_SECRET}`);
  if (got.length !== want.length || !timingSafeEqual(got, want)) throw new HttpError(401, "unauthorised");
}
