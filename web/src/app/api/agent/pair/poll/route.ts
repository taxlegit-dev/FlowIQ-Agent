import { z } from "zod";
import { db } from "@/lib/db";
import { sha256, unseal } from "@/lib/crypto";
import { json, rateLimit, readJson, route } from "@/lib/http";

const Body = z.object({ device_code: z.string().min(20).max(100) });

/** Device pairing, step 2 (agent): poll until the owner approves; the token is handed over exactly once. */
export const POST = route(async (req: Request) => {
  const { device_code } = Body.parse(await readJson(req, 10_000));
  const h = sha256(device_code);
  await rateLimit(`poll:${h}`, 200, 600);
  const [p] = await db()<{ status: string; expired: boolean }[]>`
    select status, expires_at < now() as expired from agent_pairings where device_code_hash = ${h}`;
  if (!p || p.status === "claimed") return json({ status: "expired" }, 410);
  if (p.status === "denied") return json({ status: "denied" });
  if (p.status === "pending") return p.expired ? json({ status: "expired" }, 410) : json({ status: "pending" });
  const [c] = await db()<{ token_enc: string; agent_id: string }[]>`
    with old as (select device_code_hash, token_enc, agent_id from agent_pairings
                 where device_code_hash = ${h} and status = 'approved' and token_enc is not null for update)
    update agent_pairings p set status = 'claimed', token_enc = null from old
    where p.device_code_hash = old.device_code_hash
    returning old.token_enc, old.agent_id`;
  if (!c) return json({ status: "expired" }, 410);
  return json({ status: "approved", token: unseal(c.token_enc), agent_id: c.agent_id });
});
