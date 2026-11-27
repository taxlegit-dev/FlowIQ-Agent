import { beforeAll, describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));

beforeAll(() => {
  Object.assign(process.env, {
    DATABASE_URL: "postgres://u:p@localhost:5432/db", APP_URL: "https://app.example.com", SESSION_SECRET: "s".repeat(40),
    APP_ENCRYPTION_KEY: Buffer.alloc(32, 7).toString("base64"), CRON_SECRET: "c".repeat(40), ENGINE_URL: "https://engine.example.com",
    ENGINE_SHARED_SECRET: "e".repeat(40), S3_BUCKET: "b-test", S3_REGION: "ap-south-1", S3_ACCESS_KEY_ID: "x", S3_SECRET_ACCESS_KEY: "y",
  });
});

describe("crypto", () => {
  it("hashes and verifies passwords", async () => {
    const { hashPassword, verifyPassword } = await import("@/lib/crypto");
    const h = await hashPassword("correct horse battery");
    expect(await verifyPassword("correct horse battery", h)).toBe(true);
    expect(await verifyPassword("wrong", h)).toBe(false);
  });
  it("seals and detects tampering", async () => {
    const { seal, unseal } = await import("@/lib/crypto");
    const box = seal('{"a":1}');
    expect(unseal(box)).toBe('{"a":1}');
    const parts = box.split(".");
    parts[2] = parts[2]!.slice(0, -2) + (parts[2]!.endsWith("A") ? "B" : "A") + parts[2]!.slice(-1);
    expect(() => unseal(parts.join("."))).toThrow();
  });
  it("makes readable pairing codes", async () => {
    const { userCode } = await import("@/lib/crypto");
    expect(userCode()).toMatch(/^[B-Z2-9]{4}-[B-Z2-9]{4}$/);
  });
});

describe("session", () => {
  it("round-trips and rejects forged tokens", async () => {
    const { signSession, readSession } = await import("@/lib/session");
    const t = await signSession({ sub: "u1", tid: "t1", role: "owner", sv: 1 });
    expect((await readSession(t))?.tid).toBe("t1");
    expect(await readSession(t.slice(0, -3) + "abc")).toBeNull();
  });
});

describe("engine signing matches the engine's verifier", () => {
  it("signs timestamp.body with HMAC-SHA256", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 200 }));
    const { callEngine } = await import("@/lib/engine");
    await callEngine("/v1/run", { a: 1 });
    const init = fetchSpy.mock.calls[0]![1]!;
    const h = init.headers as Record<string, string>;
    const { createHmac } = await import("node:crypto");
    expect(h["X-FlowIQ-Signature"]).toBe(createHmac("sha256", "e".repeat(40)).update(`${h["X-FlowIQ-Timestamp"]}.${init.body}`).digest("hex"));
  });
});

describe("notify", () => {
  it("refuses invalid mobile numbers before calling SmartPing", async () => {
    Object.assign(process.env, { SMARTPING_API_URL: "https://sp.example.com", SMARTPING_API_KEY: "k", SMARTPING_CAMPAIGN: "c" });
    vi.resetModules();
    const { sendWhatsApp } = await import("@/lib/notify");
    expect(await sendWhatsApp({ mobile10: "12345", params: [], ref: "r" })).toEqual({ ok: false, error: "not a valid Indian mobile number" });
  });
});

describe("storage (MinIO & S3)", () => {
  it("formats bundle keys correctly", async () => {
    const { bundleKey } = await import("@/lib/storage");
    expect(bundleKey("t1", "j1", "in")).toBe("in/t1/j1.bin");
    expect(bundleKey("t1", "j1", "out")).toBe("out/t1/j1.bin");
  });

  it("supports S3_ENDPOINT for MinIO and custom S3 providers", async () => {
    process.env.S3_ENDPOINT = "http://127.0.0.1:9000";
    process.env.S3_FORCE_PATH_STYLE = "true";
    vi.resetModules();
    const { putUrl } = await import("@/lib/storage");
    const url = await putUrl("test-key", 60);
    expect(url).toContain("127.0.0.1:9000");
    expect(url).toContain("b-test/test-key");
  });
});

import { cached, keep } from "../src/components/company/cache";
describe("company page cache", () => {
  it("keeps a copy until the company changes", () => {
    keep("rules:c1", null, { a: 1 });
    expect(cached("rules:c1", null)).toEqual({ a: 1 });
    expect(cached("rules:c1", 5)).toEqual({ a: 1 });        // adopted once the counter is known
    expect(cached("rules:c1", 5)).toEqual({ a: 1 });
    expect(cached("rules:c1", 6)).toBeUndefined();          // changed: read again
    expect(cached("rules:c2", 5)).toBeUndefined();          // other companies never share a copy
  });
});
