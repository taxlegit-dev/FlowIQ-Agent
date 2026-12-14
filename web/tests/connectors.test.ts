import { readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeAll, describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));

beforeAll(() => {
  Object.assign(process.env, {
    DATABASE_URL: "postgres://u:p@localhost:5432/db", APP_URL: "https://app.example.com", SESSION_SECRET: "s".repeat(40),
    APP_ENCRYPTION_KEY: Buffer.alloc(32, 7).toString("base64"), CRON_SECRET: "c".repeat(40), ENGINE_URL: "https://engine.example.com",
    ENGINE_SHARED_SECRET: "e".repeat(40), S3_BUCKET: "b-test", S3_REGION: "ap-south-1", S3_ACCESS_KEY_ID: "x", S3_SECRET_ACCESS_KEY: "y",
    AMAZON_SPAPI_APP_ID: "amzn1.sp.solution.test", AMAZON_LWA_CLIENT_ID: "lwa-id", AMAZON_LWA_CLIENT_SECRET: "lwa-secret",
    FLIPKART_CLIENT_ID: "fk-id", FLIPKART_CLIENT_SECRET: "fk-secret", ZOHO_CLIENT_ID: "1000.ZID", ZOHO_CLIENT_SECRET: "zoho-secret",
    GSP_PROVIDER: "generic", GSP_BASE_URL: "https://gsp.example.com/api", GSP_CLIENT_ID: "gsp-id", GSP_CLIENT_SECRET: "gsp-secret",
  });
});

type Call = { url: string; init: RequestInit };
const fake = (answers: ((c: Call) => [number, unknown])[]) => {
  const calls: Call[] = [];
  const f = (async (url: string, init: RequestInit) => {
    const c = { url, init }; calls.push(c);
    const [status, body] = answers[Math.min(calls.length - 1, answers.length - 1)]!(c);
    return new Response(typeof body === "string" ? body : JSON.stringify(body), { status });
  }) as unknown as typeof fetch;
  return { f, calls };
};

describe("connector catalogue", () => {
  it("has one entry per connector, the same ids as the engine and the agent, and real use cases", async () => {
    const { CONNECTORS } = await import("@/lib/connectors");
    const { USE_CASES } = await import("@/lib/catalogue");
    const ids = CONNECTORS.map((c) => c.def.id);
    expect(new Set(ids).size).toBe(ids.length);
    const yaml = readFileSync(join(__dirname, "..", "..", "engine", "legacy", "config", "connectors.yaml"), "utf8");
    const engineIds = [...yaml.matchAll(/^ {2}([a-z_]+):\s*$/gm)].map((m) => m[1]);
    expect(new Set(engineIds)).toEqual(new Set(ids));
    for (const c of CONNECTORS) for (const u of c.def.useCases) expect(USE_CASES.some((x) => x.id === u)).toBe(true);
    const agentCatalog = readFileSync(join(__dirname, "..", "..", "agent", "flowiq_agent", "connectors", "catalog.py"), "utf8");
    for (const c of CONNECTORS) {
      const py = join(__dirname, "..", "..", "agent", "flowiq_agent", "connectors", `${c.def.id === "gst_portal" ? "gst" : c.def.id}.py`);
      expect(readFileSync(py, "utf8")).toContain(`ID = "${c.def.id}"`);
      // the agent's Connections page shows the same checks as the web app
      expect(agentCatalog).toContain(`"use_cases": ${JSON.stringify(c.def.useCases).replaceAll(",", ", ")}`);
    }
  });
  it("words a suggestion from counts only", async () => {
    const { suggestionText } = await import("@/lib/connectors");
    expect(suggestionText({ provider: "amazon", strength: "recommended", vouchers: 140, months_without_gstr2b: 0 })).toMatch(/^140 entries in Tally involve Amazon\./);
    expect(suggestionText({ provider: "gst_portal", strength: "recommended", vouchers: 30, months_without_gstr2b: 3 })).toContain("no GSTR-2B for 3 of the last 3 months");
    expect(suggestionText({ provider: "flipkart", strength: "optional", vouchers: 9, months_without_gstr2b: 0 })).toContain("saves the monthly download");
  });
});

describe("Amazon (Login with Amazon)", () => {
  it("sends the seller to Seller Central's consent page with the one-time state", async () => {
    const { amazonAdapter } = await import("@/lib/connectors/amazon");
    const u = new URL(amazonAdapter.authorizeUrl("st4te", "https://app.example.com/api/connectors/amazon/callback"));
    expect(u.origin + u.pathname).toBe("https://sellercentral.amazon.in/apps/authorize/consent");
    expect(u.searchParams.get("application_id")).toBe("amzn1.sp.solution.test");
    expect(u.searchParams.get("state")).toBe("st4te");
    expect(u.searchParams.get("version")).toBe("beta");
  });
  it("exchanges the code for a refresh token and keeps the seller id and marketplace", async () => {
    const { amazonAdapter } = await import("@/lib/connectors/amazon");
    const { f, calls } = fake([() => [200, { access_token: "Atza|a", refresh_token: "Atzr|r", expires_in: 3600 }]]);
    const g = await amazonAdapter.exchange(new URLSearchParams({ spapi_oauth_code: "C1", selling_partner_id: "A1SELLER", state: "x" }), "https://app.example.com/cb", f);
    expect(g.secret).toBe("Atzr|r");
    expect(g.options).toMatchObject({ selling_partner_id: "A1SELLER", marketplace_id: "A21TJRUUN4KGV", region: "eu" });
    expect(calls[0]!.url).toBe("https://api.amazon.com/auth/o2/token");
    const body = new URLSearchParams(String(calls[0]!.init.body));
    expect(body.get("grant_type")).toBe("authorization_code");
    expect(body.get("client_secret")).toBe("lwa-secret");
    await expect(amazonAdapter.exchange(new URLSearchParams({ state: "x" }), "https://app.example.com/cb", f)).rejects.toThrow(/did not return/);
  });
  it("marks a refused renewal as a sign-in problem (401), not a passing error", async () => {
    const { amazonAdapter } = await import("@/lib/connectors/amazon");
    const { f } = fake([() => [400, { error: "invalid_grant" }]]);
    await expect(amazonAdapter.refresh("Atzr|old", f)).rejects.toMatchObject({ status: 400 });
  });
});

describe("Flipkart (OAuth 2)", () => {
  it("uses the authorisation code with HTTP Basic client authentication", async () => {
    const { flipkartAdapter } = await import("@/lib/connectors/flipkart");
    expect(flipkartAdapter.authorizeUrl("s", "https://app.example.com/cb")).toContain("scope=Seller_Api");
    const { f, calls } = fake([() => [200, { access_token: "fa", refresh_token: "fr", expires_in: 3600 }]]);
    const g = await flipkartAdapter.exchange(new URLSearchParams({ code: "K", state: "s" }), "https://app.example.com/cb", f);
    expect(JSON.parse(g.secret).refresh_token).toBe("fr");
    expect(calls[0]!.url).toMatch(/^https:\/\/api\.flipkart\.net\/oauth-service\/oauth\/token\?.*grant_type=authorization_code/);
    expect((calls[0]!.init.headers as Record<string, string>).Authorization).toBe("Basic " + Buffer.from("fk-id:fk-secret").toString("base64"));
  });
});

describe("Zoho CRM (OAuth 2, multi data centre)", () => {
  it("asks for offline, read-only access on Zoho's consent page", async () => {
    const { zohoCrmAdapter } = await import("@/lib/connectors/zoho_crm");
    const u = new URL(zohoCrmAdapter.authorizeUrl("st8", "https://app.example.com/api/connectors/zoho_crm/callback"));
    expect(u.origin).toBe("https://accounts.zoho.com");
    expect(u.searchParams.get("access_type")).toBe("offline");
    expect(u.searchParams.get("prompt")).toBe("consent");
    expect(u.searchParams.get("state")).toBe("st8");
    expect(u.searchParams.get("scope")!.split(",").every((s) => s.endsWith(".READ"))).toBe(true);
    expect(u.searchParams.get("scope")).not.toMatch(/contacts/i);
  });
  it("swaps the code at the user's own data centre and keeps the API address", async () => {
    const { zohoCrmAdapter } = await import("@/lib/connectors/zoho_crm");
    const { f, calls } = fake([() => [200, { access_token: "1000.A", refresh_token: "1000.R", api_domain: "https://www.zohoapis.in", expires_in: 3600 }]]);
    const g = await zohoCrmAdapter.exchange(new URLSearchParams({ code: "1000.c", location: "in", "accounts-server": "https://accounts.zoho.in" }), "https://cb", f);
    expect(calls[0]!.url).toBe("https://accounts.zoho.in/oauth/v2/token");
    expect(String(calls[0]!.init.body)).toContain("grant_type=authorization_code");
    expect(JSON.parse(g.secret)).toEqual({ refresh_token: "1000.R", accounts_server: "https://accounts.zoho.in" });
    expect(g.options).toEqual({ dc: "in", api_domain: "https://www.zohoapis.in" });
    expect(g.accountLabel).not.toContain("1000.");
  });
  it("never sends a code to an address that is not a Zoho accounts server", async () => {
    const { zohoCrmAdapter } = await import("@/lib/connectors/zoho_crm");
    const { f, calls } = fake([() => [200, {}]]);
    await expect(zohoCrmAdapter.exchange(new URLSearchParams({ code: "c", "accounts-server": "https://accounts.evil.example" }), "https://cb", f)).rejects.toThrow(/data centre/);
    const bad = fake([() => [200, { access_token: "a", refresh_token: "r", api_domain: "https://evil.example" }]]);
    await expect(zohoCrmAdapter.exchange(new URLSearchParams({ code: "c", "accounts-server": "https://accounts.zoho.in" }), "https://cb", bad.f)).rejects.toThrow(/API address/);
    expect(calls).toHaveLength(0);
  });
  it("renews at the same data centre; a revoked sign-in (200 with an error) is a 401", async () => {
    const { zohoCrmAdapter } = await import("@/lib/connectors/zoho_crm");
    const secret = JSON.stringify({ refresh_token: "1000.R", accounts_server: "https://accounts.zoho.eu" });
    const ok = fake([() => [200, { access_token: "1000.N", expires_in: 3600 }]]);
    expect((await zohoCrmAdapter.refresh(secret, ok.f)).token).toBe("1000.N");
    expect(ok.calls[0]!.url).toBe("https://accounts.zoho.eu/oauth/v2/token");
    const gone = fake([() => [200, { error: "invalid_code" }]]);
    await expect(zohoCrmAdapter.refresh(secret, gone.f)).rejects.toMatchObject({ status: 401 });
  });
});

describe("GST Portal through a GSP", () => {
  it("requests the OTP, opens a session and fetches a return; 'not filed' is null; an ended session is a 401", async () => {
    const { gstAdapter, GSTIN_RE } = await import("@/lib/connectors/gst");
    expect(GSTIN_RE.test("09AAAAA4821H1ZQ")).toBe(true);
    expect(GSTIN_RE.test("09AAAAA4821H1Z")).toBe(false);
    const { f, calls } = fake([() => [200, { txn: "T1" }], () => [200, { auth_token: "S1", expiry: 21600 }],
                               () => [200, { data: { rtnprd: "102026", docdata: { b2b: [] } } }], () => [404, {}]]);
    expect((await gstAdapter.requestOtp({ gstin: "09AAAAA4821H1ZQ", username: "acme" }, f)).ref).toBe("T1");
    const g = await gstAdapter.verifyOtp({ gstin: "09AAAAA4821H1ZQ", username: "acme", otp: "123456", ref: "T1" }, f);
    expect(g.options).toMatchObject({ gstin: "09AAAAA4821H1ZQ", gsp: "generic" });
    expect(JSON.parse(g.secret).session).toBe("S1");
    expect(await gstAdapter.fetchReturn(g.secret, "gstr2b", "102026", f)).toMatchObject({ rtnprd: "102026" });
    expect(await gstAdapter.fetchReturn(g.secret, "gstr1", "102026", f)).toBeNull();
    expect(calls[0]!.url).toBe("https://gsp.example.com/api/taxpayer/otp");
    expect((calls[2]!.init.headers as Record<string, string>)["auth-token"]).toBe("S1");
    expect(calls[2]!.url).toBe("https://gsp.example.com/api/returns/gstr2b?gstin=09AAAAA4821H1ZQ&period=102026");
    const old = JSON.stringify({ session: "S0", gstin: "09AAAAA4821H1ZQ", username: "acme", expires_at: "2020-01-01T00:00:00Z" });
    await expect(gstAdapter.fetchReturn(old, "gstr2b", "102026", f)).rejects.toMatchObject({ status: 401 });
  });
});

describe("Sign in with FlowIQ: the server only renews, the agent keeps the sign-in", () => {
  it("renews from the sign-in the agent sends, and turns a refused one into 'sign in again' (401)", async () => {
    const { renewToken } = await import("@/lib/connectors");
    const real = globalThis.fetch;
    try {
      globalThis.fetch = (async () => new Response(JSON.stringify({ access_token: "Atza|new", expires_in: 3600 }), { status: 200 })) as unknown as typeof fetch;
      const r = await renewToken("amazon", "Atzr|kept-on-the-pc");
      expect(r.access_token).toBe("Atza|new");
      expect(r.expires_in).toBeGreaterThan(3500);
      globalThis.fetch = (async () => new Response(JSON.stringify({ error: "invalid_grant" }), { status: 400 })) as unknown as typeof fetch;
      await expect(renewToken("amazon", "Atzr|old")).rejects.toMatchObject({ status: 401 });
      await expect(renewToken("gst_portal", "x".repeat(20))).rejects.toMatchObject({ status: 400 });
    } finally {
      globalThis.fetch = real;
    }
  });
});
