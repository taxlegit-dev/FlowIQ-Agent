import { z } from "zod";
import { db } from "@/lib/db";
import { env } from "@/lib/env";
import { randomToken, sha256, userCode } from "@/lib/crypto";
import { clientIp, json, rateLimit, readJson, route } from "@/lib/http";

const Body = z.object({ agent_name: z.string().trim().min(1).max(60) });

/** Device pairing, step 1 (agent): get a one-time code the signed-in owner approves at /device. */
export const POST = route(async (req: Request) => {
  await rateLimit(`pair:${clientIp(req)}`, 10, 3600);
  const { agent_name } = Body.parse(await readJson(req, 10_000));
  const device_code = randomToken(32);
  let code = userCode();
  for (let i = 0; i < 3; i++) {
    const r = await db()`insert into agent_pairings (device_code_hash, user_code, agent_name, expires_at)
                         values (${sha256(device_code)}, ${code}, ${agent_name}, now() + interval '10 minutes')
                         on conflict (user_code) do nothing returning user_code`;
    if (r.length) break;
    code = userCode();
  }
  const base = env().APP_URL;
  return json({ device_code, user_code: code, verification_uri: `${base}/device`,
                verification_uri_complete: `${base}/device?code=${encodeURIComponent(code)}`, expires_in: 600, interval: 5 });
});
