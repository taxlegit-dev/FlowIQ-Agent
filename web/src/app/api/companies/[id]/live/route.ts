import { z } from "zod";
import { currentUser } from "@/lib/auth";
import { db } from "@/lib/db";
import { HttpError, json, route } from "@/lib/http";

/** What an open company page watches: a change counter (bumped by every send, reply, delivery status, decision and job
 *  step) and the current run's status. Tiny and cheap, so the page can ask every few seconds while it is visible. */
export const dynamic = "force-dynamic";

export const GET = route(async (_req: Request, ctx: { params: Promise<{ id: string }> }) => {
  const u = await currentUser();
  if (!u) throw new HttpError(401, "sign in again");
  const { id } = await ctx.params;
  if (!z.string().uuid().safeParse(id).success) throw new HttpError(404, "not found");
  const [c] = await db()<{ seq: string; job_id: string | null; job_status: string | null; job_mode: string | null }[]>`
    select c.change_seq::text as seq, j.id as job_id, j.status as job_status, j.mode as job_mode
    from companies c left join lateral (select id, status, mode from jobs where company_id = c.id order by created_at desc limit 1) j on true
    where c.id = ${id} and c.tenant_id = ${u.tenant_id}`;
  if (!c) throw new HttpError(404, "not found");
  const res = json({ seq: Number(c.seq), job: c.job_id ? { id: c.job_id, status: c.job_status, mode: c.job_mode } : null });
  res.headers.set("Cache-Control", "no-store");
  return res;
});
