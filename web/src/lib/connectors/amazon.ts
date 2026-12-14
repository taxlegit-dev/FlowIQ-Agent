import "server-only";
import { env } from "../env";
import { type ConnectorDef, type Fetcher, type OAuthAdapter, ConnectorError, call, expiry, str } from "./types";

/** Amazon Selling Partner API, authorised by the seller in Seller Central (website authorisation workflow, Login with Amazon).
 *  The refresh token is kept here (sealed); the agent gets a one-hour access token per run and calls the SP-API itself. */
export const AMAZON: ConnectorDef = {
  id: "amazon", name: "Amazon Seller Central", short: "Amazon", auth: "oauth",
  adds: ["Settlement reports", "All Orders report", "Tax report (MTR B2B / B2C)", "FBA customer returns", "FBA inventory ledger", "FBA reimbursements", "Active listings"],
  useCases: ["UC9", "UC47", "UC48", "UC49", "UC50", "UC51", "UC52", "UC54"],
  benefit: "Every order, settlement, fee, refund, TCS and FBA stock movement matched to the books.",
  manual: "Seller Central > Reports: download the same reports into a folder added in the FlowIQ agent.",
  notes: ["The tax reports (MTR) need the Tax Invoicing role on the seller account; without it the other reports are still fetched."],
};

const LWA_TOKEN = "https://api.amazon.com/auth/o2/token";
export const MARKETPLACE_IN = "A21TJRUUN4KGV";

async function token(f: Fetcher, form: Record<string, string>) {
  const e = env();
  const body = new URLSearchParams({ ...form, client_id: e.AMAZON_LWA_CLIENT_ID, client_secret: e.AMAZON_LWA_CLIENT_SECRET });
  return call(f, LWA_TOKEN, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" }, body });
}

export const amazonAdapter: OAuthAdapter = {
  kind: "oauth",
  configured: () => !!(env().AMAZON_SPAPI_APP_ID && env().AMAZON_LWA_CLIENT_ID && env().AMAZON_LWA_CLIENT_SECRET),
  authorizeUrl(state, redirectUri) {
    const e = env();
    const q = new URLSearchParams({ application_id: e.AMAZON_SPAPI_APP_ID, state, redirect_uri: redirectUri });
    if (e.AMAZON_SPAPI_DRAFT === "true") q.set("version", "beta");
    return `${e.AMAZON_SELLER_CENTRAL_URL.replace(/\/$/, "")}/apps/authorize/consent?${q}`;
  },
  async exchange(params, redirectUri, f = fetch) {
    const code = params.get("spapi_oauth_code"), seller = params.get("selling_partner_id");
    if (!code || !seller) throw new ConnectorError("Amazon did not return an authorisation - start the connection again");
    const r = await token(f, { grant_type: "authorization_code", code, redirect_uri: redirectUri });
    if (!r.refresh_token) throw new ConnectorError("Amazon did not grant access");
    return {
      secret: str(r.refresh_token), accountLabel: `Seller ${seller}`,
      options: { region: env().AMAZON_SPAPI_REGION, marketplace_id: MARKETPLACE_IN, selling_partner_id: seller },
      access: r.access_token ? { token: str(r.access_token), expiresAt: expiry(r.expires_in) } : undefined,
    };
  },
  async refresh(secret, f = fetch) {
    const r = await token(f, { grant_type: "refresh_token", refresh_token: secret });
    if (!r.access_token) throw new ConnectorError("Amazon did not renew the access", 401);
    return { token: str(r.access_token), expiresAt: expiry(r.expires_in) };
  },
};
