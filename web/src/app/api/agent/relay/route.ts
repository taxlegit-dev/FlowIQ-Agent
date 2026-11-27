import { authAgent } from "@/lib/agent-auth";
import { db } from "@/lib/db";
import { unseal } from "@/lib/crypto";
import { json, route } from "@/lib/http";

export const maxDuration = 40;

const HOLD_MS = 25_000;           // the agent waits up to 35 s; a request that arrives while it waits is handed over at once

/** The agent collects pending requests from the web app (decrypted only for the agent that owns them). Long poll: the
 *  request is held open until something arrives (checked every 300 ms) or HOLD_MS passes, so an approval, a page read or
 *  a "work is waiting" notice reaches the PC in under a second instead of at the agent's next look. */
export const GET = route(async (req: Request) => {
  const agent = await authAgent(req);
  const until = Date.now() + HOLD_MS;
  for (;;) {
    const rows = await db()<{ id: string; kind: string; params_enc: string }[]>`
      update relay_requests set status = 'taken'
      where id in (select id from relay_requests where agent_id = ${agent.id} and status = 'pending' and expires_at > now()
                   order by created_at for update skip locked limit 10)
      returning id, kind, params_enc`;
    if (rows.length || Date.now() > until || req.signal.aborted)
      return json({ requests: rows.map((r) => ({ id: r.id, kind: r.kind, params: JSON.parse(unseal(r.params_enc)) })) });
    await new Promise((res) => setTimeout(res, 300));
  }
});
