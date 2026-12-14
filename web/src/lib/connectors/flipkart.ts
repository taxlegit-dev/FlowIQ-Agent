import "server-only";
import { env } from "../env";
import { type ConnectorDef, type OAuthAdapter, ConnectorError, call, expiry, str } from "./types";

/** Flipkart Marketplace Seller APIs, authorised by the seller (OAuth 2, authorization-code flow). */
export const FLIPKART: ConnectorDef = {
  id: "flipkart", name: "Flipkart Seller Hub", short: "Flipkart", auth: "oauth",
  adds: ["Orders and shipments", "Returns"],
  useCases: ["UC66"],
  benefit: "Orders, returns and payouts matched to the books: missing sales, credit notes and short settlements found.",
  manual: "Seller Hub > Reports: download the orders, returns and payments reports into a folder added in the FlowIQ agent.",
  notes: ["Flipkart's payouts are not offered through its API: add the Seller Hub payments report to a folder in the agent."],
};

const basic = () => "Basic " + Buffer.from(`${env().FLIPKART_CLIENT_ID}:${env().FLIPKART_CLIENT_SECRET}`).toString("base64");
const tokenUrl = (q: Record<string, string>) => `${env().FLIPKART_API_BASE.replace(/\/$/, "")}/oauth-service/oauth/token?${new URLSearchParams(q)}`;

export const flipkartAdapter: OAuthAdapter = {
  kind: "oauth",
  configured: () => !!(env().FLIPKART_CLIENT_ID && env().FLIPKART_CLIENT_SECRET),
  authorizeUrl(state, redirectUri) {
    const q = new URLSearchParams({ client_id: env().FLIPKART_CLIENT_ID, redirect_uri: redirectUri, response_type: "code", scope: "Seller_Api", state });
    return `${env().FLIPKART_API_BASE.replace(/\/$/, "")}/oauth-service/oauth/authorize?${q}`;
  },
  async exchange(params, redirectUri, f = fetch) {
    const code = params.get("code");
    if (!code) throw new ConnectorError("Flipkart did not return an authorisation - start the connection again");
    const r = await call(f, tokenUrl({ redirect_uri: redirectUri, grant_type: "authorization_code", state: params.get("state") ?? "", code }),
      { method: "GET", headers: { Authorization: basic(), Accept: "application/json" } });
    if (!r.access_token) throw new ConnectorError("Flipkart did not grant access");
    return {
      secret: JSON.stringify({ refresh_token: str(r.refresh_token), access_token: str(r.access_token) }), accountLabel: "Flipkart seller account", options: {},
      access: { token: str(r.access_token), expiresAt: expiry(r.expires_in, 3600) },
    };
  },
  async refresh(secret, f = fetch) {
    const s = JSON.parse(secret) as { refresh_token?: string };
    if (!s.refresh_token) throw new ConnectorError("Flipkart gave no renewal token - reconnect Flipkart", 401);
    const r = await call(f, tokenUrl({ grant_type: "refresh_token", refresh_token: s.refresh_token }), { method: "GET", headers: { Authorization: basic(), Accept: "application/json" } });
    if (!r.access_token) throw new ConnectorError("Flipkart did not renew the access", 401);
    return { token: str(r.access_token), expiresAt: expiry(r.expires_in, 3600),
             secret: r.refresh_token ? JSON.stringify({ refresh_token: str(r.refresh_token) }) : undefined };
  },
};
