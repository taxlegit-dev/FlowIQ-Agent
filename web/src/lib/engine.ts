import "server-only";
import { createHmac } from "node:crypto";
import { env } from "./env";

export type EngineResult<T> = { ok: true; data: T } | { ok: false; status: number; error: string };

/** Signed call to the FlowIQ engine (HMAC-SHA256 over "<timestamp>.<body>", verified by engine/flowiq_engine/security.py). */
export async function callEngine<T>(path: string, body: unknown, timeoutMs = 1_800_000): Promise<EngineResult<T>> {
  const raw = JSON.stringify(body);
  const ts = Math.floor(Date.now() / 1000).toString();
  const sig = createHmac("sha256", env().ENGINE_SHARED_SECRET).update(`${ts}.${raw}`).digest("hex");
  try {
    const r = await fetch(`${env().ENGINE_URL}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-FlowIQ-Timestamp": ts, "X-FlowIQ-Signature": sig },
      body: raw,
      signal: AbortSignal.timeout(timeoutMs),
      cache: "no-store",
    });
    const data = await r.json().catch(() => ({}));
    return r.ok ? { ok: true, data: data as T } : { ok: false, status: r.status, error: String((data as { detail?: string }).detail ?? r.statusText) };
  } catch (e) {
    return { ok: false, status: 0, error: e instanceof Error && e.name === "TimeoutError" ? "engine timed out" : "engine unreachable" };
  }
}
