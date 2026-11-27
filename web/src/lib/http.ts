import "server-only";
import { NextResponse } from "next/server";
import { ZodError } from "zod";
import { db } from "./db";

export class HttpError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export const json = (data: unknown, status = 200) =>
  NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });

/** Wraps a route handler: validation errors -> 400, HttpError -> its status, anything else -> 500 without details. */
export function route<A extends unknown[]>(fn: (...a: A) => Promise<Response>) {
  return async (...a: A): Promise<Response> => {
    try {
      return await fn(...a);
    } catch (e) {
      if (e instanceof HttpError) return json({ error: e.message }, e.status);
      if (e instanceof ZodError) return json({ error: "invalid request", issues: e.issues.slice(0, 5).map((i) => `${i.path.join(".")}: ${i.message}`) }, 400);
      console.error("route error", e instanceof Error ? `${e.name}: ${e.message}` : e);
      return json({ error: "internal error" }, 500);
    }
  };
}

export async function readJson(req: Request, limit = 1_000_000): Promise<unknown> {
  const text = await req.text();
  if (text.length > limit) throw new HttpError(413, "request too large");
  try {
    return text ? JSON.parse(text) : {};
  } catch {
    throw new HttpError(400, "invalid JSON");
  }
}

/** Fixed-window limiter in Postgres (works across serverless instances). */
export async function rateLimit(key: string, limit: number, windowSec: number): Promise<void> {
  const [r] = await db()<{ count: number }[]>`
    insert into rate_limits (key, count, window_start) values (${key}, 1, now())
    on conflict (key) do update set
      count = case when rate_limits.window_start < now() - make_interval(secs => ${windowSec}) then 1 else rate_limits.count + 1 end,
      window_start = case when rate_limits.window_start < now() - make_interval(secs => ${windowSec}) then now() else rate_limits.window_start end
    returning count`;
  if ((r?.count ?? 0) > limit) throw new HttpError(429, "too many requests, try again shortly");
}

export function clientIp(req: Request): string {
  return (req.headers.get("x-forwarded-for") ?? "").split(",")[0]?.trim() || "unknown";
}
