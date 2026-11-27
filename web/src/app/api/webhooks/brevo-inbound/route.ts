import { timingSafeEqual } from "node:crypto";
import { z } from "zod";
import { db } from "@/lib/db";
import { env } from "@/lib/env";
import { callEngine } from "@/lib/engine";
import { HttpError, json, readJson, route } from "@/lib/http";
import { post } from "@/lib/relay";

export const maxDuration = 120;

type Reply = { type: string; summary: string; promised_amount?: number | null; promised_date?: string | null; confidence: number };
const Addr = z.object({ Address: z.string().optional().nullable(), Name: z.string().optional().nullable() }).passthrough();
const Item = z.object({
  To: z.array(Addr).optional().default([]), Recipients: z.array(z.string()).optional().default([]),
  From: Addr.optional(), Subject: z.string().optional().default(""), SentAtDate: z.string().optional().default(""),
  ExtractedMarkdownMessage: z.string().optional().nullable(), RawTextBody: z.string().optional().nullable(),
}).passthrough();

/** Brevo inbound parsing: replies to reply+<token>@BREVO_INBOUND_DOMAIN are classified by Claude (engine) and the result
 *  is handed to the company's agent, which records it locally (evidence/replies.csv and the follow-up feed) and the
 *  agent works out the next follow-up step on the PC at once. FlowIQ keeps nothing. */
export const POST = route(async (req: Request) => {
  const e = env();
  const got = Buffer.from(new URL(req.url).searchParams.get("token") ?? "");
  const want = Buffer.from(e.BREVO_INBOUND_SECRET);
  if (!want.length || got.length !== want.length || !timingSafeEqual(got, want)) throw new HttpError(401, "unauthorised");
  const items = z.object({ items: z.array(Item).max(50) }).parse(await readJson(req, 4_000_000)).items;
  let handled = 0;
  for (const it of items) {
    const addrs = [...it.To.map((a) => a.Address ?? ""), ...it.Recipients];
    const token = addrs.map((a) => /^reply\+([A-Za-z0-9_-]{16,64})@/i.exec(a)?.[1]).find(Boolean);
    if (!token) continue;
    const [r] = await db()<{ tenant_id: string; company_id: string; finding_id: string; company_key: string; agent_id: string | null }[]>`
      select r.tenant_id, r.company_id, r.finding_id, c.company_key, c.agent_id from reply_routes r join companies c on c.id = r.company_id
      where r.token = ${token} and r.expires_at > now()`;
    if (!r?.agent_id) continue;
    const body = (it.ExtractedMarkdownMessage || it.RawTextBody || "").slice(0, 12_000);
    const res = await callEngine<Reply>("/v1/ai/reply", {
      email: { from: it.From?.Address ?? "", subject: it.Subject.slice(0, 300), date: it.SentAtDate, body },
      context: { finding_id: r.finding_id },
    }, 60_000);
    if (!res.ok) { console.warn("reply classification failed", res.status); continue; }
    await post(r.tenant_id, r.agent_id, "add_reply", {
      company_key: r.company_key, finding_id: r.finding_id, date: it.SentAtDate.slice(0, 10), type: res.data.type,
      summary: res.data.summary, promised_amount: res.data.promised_amount ?? "", promised_date: res.data.promised_date ?? "",
      at: it.SentAtDate || new Date().toISOString(), from: it.From?.Address ?? "",
    });
    // the agent records the reply and works out the next follow-up step on the PC within seconds, then the open
    // dashboards reload (no engine run needed)
    handled++;
  }
  return json({ ok: true, handled });
});
