import "server-only";
import { env } from "../env";
import { type ConnectorDef, type OtpAdapter, ConnectorError, call, str } from "./types";

/** GST Portal through a GST Suvidha Provider (GSP). The taxpayer enables "API access" on the GST Portal once (Profile > Manage
 *  API Access), then signs in here with the GST Portal user name and the OTP the portal sends. The GSP account (client id /
 *  secret) is FlowIQ's, so returns are fetched by this server on the agent's request and handed straight to it - never stored.
 *
 *  GSPs differ in their API: each is one adapter below, chosen by GSP_PROVIDER. "generic" works with a GSP wrapper that offers
 *  these JSON calls (most do, under their own paths - set them in PATHS for that GSP):
 *    POST {base}/taxpayer/otp      {gstin, username}             -> {ref | txn}
 *    POST {base}/taxpayer/session  {gstin, username, otp, ref}   -> {session | auth_token, expires_at | expiry (seconds)}
 *    GET  {base}/returns/{kind}?gstin=&period=MMYYYY              -> the portal's JSON for that return (404 / empty = not filed) */
export const GST: ConnectorDef = {
  id: "gst_portal", name: "GST Portal (through a GST Suvidha Provider)", short: "GST Portal", auth: "otp",
  adds: ["GSTR-2B (monthly)", "GSTR-1 summary", "GSTR-3B summary"],
  useCases: ["UC6", "UC38", "UC65"],
  benefit: "Input credit checked bill by bill against GSTR-2B every month, and output tax against GSTR-1 / GSTR-3B.",
  manual: "GST Portal > Returns dashboard: download GSTR-2B (JSON) each month into a folder added in the FlowIQ agent.",
  notes: ["Enable API access once on the GST Portal (Profile > Manage API Access). The session lasts as long as chosen there (up to 30 days); then verify a new OTP."],
};

const PATHS: Record<string, { otp: string; session: string; ret: (k: string) => string }> = {
  generic: { otp: "/taxpayer/otp", session: "/taxpayer/session", ret: (k) => `/returns/${k}` },
};

const cfg = () => {
  const e = env();
  const p = PATHS[(e.GSP_PROVIDER || "generic").toLowerCase()];
  if (!p || !e.GSP_BASE_URL) throw new ConnectorError("No GST Suvidha Provider is set up on this FlowIQ server");
  return { base: e.GSP_BASE_URL.replace(/\/$/, ""), p, h: { "client-id": e.GSP_CLIENT_ID, "client-secret": e.GSP_CLIENT_SECRET, "Content-Type": "application/json", Accept: "application/json" } };
};

export const GSTIN_RE = /^[0-3][0-9][A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/;

export const gstAdapter: OtpAdapter = {
  kind: "otp",
  configured: () => !!(env().GSP_BASE_URL && env().GSP_CLIENT_ID && env().GSP_CLIENT_SECRET && PATHS[(env().GSP_PROVIDER || "generic").toLowerCase()]),
  async requestOtp({ gstin, username }, f = fetch) {
    const { base, p, h } = cfg();
    const r = await call(f, base + p.otp, { method: "POST", headers: h, body: JSON.stringify({ gstin, username }) });
    return { ref: str(r.ref || r.txn || r.transaction_id) };
  },
  async verifyOtp({ gstin, username, otp, ref }, f = fetch) {
    const { base, p, h } = cfg();
    const r = await call(f, base + p.session, { method: "POST", headers: h, body: JSON.stringify({ gstin, username, otp, ref, txn: ref }) });
    const session = str(r.session || r.auth_token || r.token);
    if (!session) throw new ConnectorError("The GST Portal did not accept the OTP");
    const secs = Number(r.expiry ?? r.expires_in ?? 0);
    const exp = r.expires_at ? new Date(str(r.expires_at)) : new Date(Date.now() + (secs > 0 ? secs : 6 * 3600) * 1000);
    return { secret: JSON.stringify({ session, gstin, username, expires_at: exp.toISOString() }), accountLabel: `GSTIN ${gstin}`,
             options: { gstin, gsp: env().GSP_PROVIDER || "generic", session_expires_at: exp.toISOString() } };
  },
  async fetchReturn(secret, kind, period, f = fetch) {
    const { base, p, h } = cfg();
    const s = JSON.parse(secret) as { session: string; gstin: string; username: string; expires_at?: string };
    if (s.expires_at && new Date(s.expires_at) < new Date()) throw new ConnectorError("The GST Portal session has expired - verify a new OTP", 401);
    try {
      const r = await call(f, `${base}${p.ret(kind)}?${new URLSearchParams({ gstin: s.gstin, period })}`,
        { method: "GET", headers: { ...h, "auth-token": s.session, username: s.username, gstin: s.gstin }, timeoutMs: 90_000 });
      const data = (r.data ?? r) as Record<string, unknown>;
      return data && Object.keys(data).length ? data : null;
    } catch (e) {
      if (e instanceof ConnectorError && e.status === 404) return null;       // not filed / not generated yet
      throw e;
    }
  },
};
