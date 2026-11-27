import { timingSafeEqual } from "node:crypto";
import { z } from "zod";
import { db } from "@/lib/db";
import { env } from "@/lib/env";
import { HttpError, json, readJson, route } from "@/lib/http";
import { post } from "@/lib/relay";

/** What each Brevo transactional event means for the sender, in the words the Action Hub shows. */
const STATUS: Record<string, { label: string; rank: number }> = {
  request: { label: "Sent", rank: 1 }, deferred: { label: "Delayed by the receiving server", rank: 2 },
  delivered: { label: "Delivered", rank: 3 }, opened: { label: "Opened", rank: 4 }, unique_opened: { label: "Opened", rank: 4 },
  click: { label: "Opened (link clicked)", rank: 5 },
  soft_bounce: { label: "Bounced (mailbox full or unavailable)", rank: 8 }, hard_bounce: { label: "Bounced (address does not exist)", rank: 9 },
  invalid_email: { label: "Bounced (invalid address)", rank: 9 }, blocked: { label: "Blocked by Brevo", rank: 9 },
  spam: { label: "Marked as spam by the recipient", rank: 9 }, error: { label: "Not delivered (error)", rank: 9 },
};

const Ev = z.object({ event: z.string(), "message-id": z.string().optional(), message_id: z.string().optional(), email: z.string().optional(),
  date: z.string().optional(), ts_event: z.number().optional() }).passthrough();

/** Brevo transactional webhook: delivered / opened / bounced / blocked for each email FlowIQ sent. The send is found by
 *  Brevo's message id (stored when it was sent); the status goes to the company's agent, which records it on the action and
 *  works out the next follow-up step (a bounce stops the reminders until the address is corrected). FlowIQ keeps only the
 *  latest status word. */
export const POST = route(async (req: Request) => {
  const e = env();
  const got = Buffer.from(new URL(req.url).searchParams.get("token") ?? "");
  const want = Buffer.from(e.BREVO_EVENTS_SECRET || e.BREVO_INBOUND_SECRET);
  if (!want.length || got.length !== want.length || !timingSafeEqual(got, want)) throw new HttpError(401, "unauthorised");
  const raw = await readJson(req, 2_000_000);
  const items = z.array(Ev).max(500).parse(Array.isArray(raw) ? raw : (raw as { items?: unknown[] })?.items ?? [raw]);
  let handled = 0;
  for (const it of items) {
    const st = STATUS[it.event];
    const mid = it["message-id"] ?? it.message_id;
    if (!st || !mid) continue;
    const [d] = await db()<{ company_id: string; tenant_id: string; finding_id: string | null; step: string | null; provider_status: string | null;
                             agent_id: string | null; company_key: string }[]>`
      select d.company_id, d.tenant_id, d.finding_id, d.step, d.provider_status, c.agent_id, c.company_key
      from deliveries d join companies c on c.id = d.company_id where d.provider_ref = ${mid} limit 1`;
    if (!d?.finding_id || !d.agent_id) continue;
    const cur = Object.values(STATUS).find((x) => x.label === d.provider_status);
    const retried = cur?.label === STATUS.soft_bounce!.label && st.rank >= 3 && st.rank <= 5;   // a soft bounce Brevo later delivered
    if (cur && cur.rank >= st.rank && !retried) continue;            // never step back (e.g. "Delivered" after "Opened")
    await db()`update deliveries set provider_status = ${st.label} where provider_ref = ${mid}`;
    const at = it.ts_event ? new Date(it.ts_event * 1000).toISOString() : (it.date ? new Date(it.date).toISOString() : new Date().toISOString());
    await post(d.tenant_id, d.agent_id, "delivery_status", {
      company_key: d.company_key, finding_id: d.finding_id, step: d.step ?? "0", status: st.label, event: it.event, at });
    handled++;
  }
  return json({ ok: true, handled });
});
