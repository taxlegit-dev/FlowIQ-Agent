import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));

// A stand-in for the postgres client: records every query and answers from a list of (pattern -> rows) rules.
type Rule = { match: RegExp; rows: unknown[] };
const calls: { text: string; values: unknown[] }[] = [];
let rules: Rule[] = [];
function fakeSql(strings: TemplateStringsArray, ...values: unknown[]) {
  const text = strings.join("?").replace(/\s+/g, " ").trim();
  calls.push({ text, values });
  const r = rules.find((x) => x.match.test(text));
  return Promise.resolve(r ? r.rows : []);
}
(fakeSql as unknown as { json: (v: unknown) => unknown }).json = (v: unknown) => v;

vi.mock("@/lib/db", () => ({ db: () => fakeSql }));
vi.mock("@/lib/storage", () => ({
  bundleKey: (t: string, j: string, d: string) => `${d}/${t}/${j}.bin`,
  getUrl: async () => "https://s3.example.com/get", putUrl: async () => "https://s3.example.com/put",
  removeObjects: async () => undefined,
}));
vi.mock("@/lib/engine", () => ({ callEngine: vi.fn() }));
vi.mock("@/lib/crypto", () => ({ seal: (s: string) => s, unseal: (s: string) => s }));

const TIMED_OUT = /status = 'processing' and locked_until < now\(\) returning id, attempts/;

beforeEach(() => { calls.length = 0; rules = []; });

describe("engine retries are bounded (each engine call spends API credit)", () => {
  it("an engine call that timed out is a failed attempt, retried with backoff while attempts remain", async () => {
    rules = [{ match: TIMED_OUT, rows: [{ id: "j1", attempts: 2 }] }];
    const { sweep } = await import("@/lib/jobs");
    const out = await sweep();
    expect(out.timed_out).toBe(1);
    const retry = calls.find((c) => c.text.startsWith("update jobs set status = ?, error = ?"));
    expect(retry?.values[0]).toBe("engine_ready");
    expect(String(retry?.values[1])).toMatch(/did not answer in time/);
    expect(calls.some((c) => c.text.includes("status = 'failed'"))).toBe(false);
  });

  it("after the last attempt the run is failed, not re-run", async () => {
    rules = [{ match: TIMED_OUT, rows: [{ id: "j2", attempts: 3 }] }];
    const { sweep } = await import("@/lib/jobs");
    await sweep();
    expect(calls.some((c) => c.text.includes("update jobs set status = 'failed'") && c.values.includes("j2"))).toBe(true);
    expect(calls.some((c) => c.text.startsWith("update jobs set status = ?, error = ?"))).toBe(false);
  });

  it("the engine is started only for jobs waiting for it, and every start counts as an attempt", async () => {
    const { sweep, advance } = await import("@/lib/jobs");
    await sweep();
    const ready = calls.find((c) => c.text.startsWith("select id from jobs where status = 'engine_ready'"));
    expect(ready).toBeDefined();
    expect(ready!.text).not.toContain("'processing'");            // a timed-out job is never picked straight up again
    await advance("j3");
    const claim = calls.find((c) => c.text.startsWith("update jobs set status = 'processing'"));
    expect(claim?.text).toContain("attempts = attempts + 1");
    expect(claim?.text).not.toContain("locked_until < now()");
  });
});
