import "server-only";
import { env } from "../env";
import { type ConnectorDef, type Fetcher, type OAuthAdapter, ConnectorError, call, expiry, str } from "./types";

/** Zoho CRM, authorised by a CRM user on Zoho's consent page (OAuth 2.0, server-based client with Multi-DC on).
 *  Zoho keeps each organisation in one data centre: the consent reply names its accounts server, and the token reply names the
 *  API address (api_domain) the agent calls. Read-only scopes; Contacts are not asked for. */
export const ZOHO_CRM: ConnectorDef = {
  id: "zoho_crm", name: "Zoho CRM", short: "Zoho CRM", auth: "oauth",
  adds: ["Deals and pipeline stages", "Accounts", "Deal owners"],
  useCases: ["UC67"],
  benefit: "Sales pipeline, forecast and stuck or overdue deals on the dashboard, and deals won in CRM checked against the invoices in Tally.",
  manual: "Zoho CRM > Deals and Accounts > export to CSV into a folder added in the FlowIQ agent.",
  notes: ["Read-only: FlowIQ never changes anything in Zoho CRM. Contacts (personal data) are not read."],
};

export const ZOHO_SCOPES = ["ZohoCRM.modules.deals.READ", "ZohoCRM.modules.accounts.READ", "ZohoCRM.settings.fields.READ",
  "ZohoCRM.users.READ", "ZohoCRM.org.READ"];

/** Zoho accounts servers per data centre: only these are ever sent a code or a refresh token. */
export const ZOHO_ACCOUNTS: Record<string, string> = {
  in: "https://accounts.zoho.in", com: "https://accounts.zoho.com", eu: "https://accounts.zoho.eu", "com.au": "https://accounts.zoho.com.au",
  jp: "https://accounts.zoho.jp", ca: "https://accounts.zohocloud.ca", sa: "https://accounts.zoho.sa", uk: "https://accounts.zoho.uk",
};
const API_HOST = /^https:\/\/(www\.)?zohoapis\.[a-z]{2,3}(\.[a-z]{2})?$/;

const dcOf = (accounts: string) => Object.entries(ZOHO_ACCOUNTS).find(([, v]) => v === accounts.replace(/\/$/, ""))?.[0];

async function token(f: Fetcher, accounts: string, form: Record<string, string>) {
  const e = env();
  const body = new URLSearchParams({ ...form, client_id: e.ZOHO_CLIENT_ID, client_secret: e.ZOHO_CLIENT_SECRET });
  const r = await call(f, `${accounts}/oauth/v2/token`, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" }, body });
  // Zoho answers 200 with {"error": "invalid_code"} for a used or revoked code / refresh token
  if (r.error) throw new ConnectorError(r.error === "invalid_code" ? "Zoho no longer accepts this sign-in" : "Zoho refused the sign-in", 401);
  return r;
}

export const zohoCrmAdapter: OAuthAdapter = {
  kind: "oauth",
  configured: () => !!(env().ZOHO_CLIENT_ID && env().ZOHO_CLIENT_SECRET),
  authorizeUrl(state, redirectUri) {
    const q = new URLSearchParams({ response_type: "code", client_id: env().ZOHO_CLIENT_ID, scope: ZOHO_SCOPES.join(","), redirect_uri: redirectUri,
      access_type: "offline", prompt: "consent", state });
    return `https://accounts.zoho.com/oauth/v2/auth?${q}`;   // the .com consent page sends users of every data centre to their own
  },
  async exchange(params, redirectUri, f = fetch) {
    const code = params.get("code");
    const accounts = (params.get("accounts-server") ?? "https://accounts.zoho.com").replace(/\/$/, "");
    const dc = dcOf(accounts);
    if (!code) throw new ConnectorError("Zoho did not return an authorisation - start the connection again");
    if (!dc) throw new ConnectorError("Zoho named a data centre FlowIQ does not know - start the connection again");
    const r = await token(f, accounts, { grant_type: "authorization_code", code, redirect_uri: redirectUri });
    const apiDomain = str(r.api_domain);
    if (!r.refresh_token) throw new ConnectorError("Zoho did not grant offline access - start the connection again");
    if (!API_HOST.test(apiDomain)) throw new ConnectorError("Zoho returned an API address FlowIQ does not know");
    return {
      secret: JSON.stringify({ refresh_token: str(r.refresh_token), accounts_server: accounts }),
      accountLabel: `Zoho CRM (${params.get("location") ?? dc})`,
      options: { dc, api_domain: apiDomain },
      access: r.access_token ? { token: str(r.access_token), expiresAt: expiry(r.expires_in) } : undefined,
    };
  },
  async refresh(secret, f = fetch) {
    let s: { refresh_token?: string; accounts_server?: string };
    try {
      s = JSON.parse(secret);
    } catch {
      throw new ConnectorError("this Zoho sign-in is not readable - sign in again", 401);
    }
    const accounts = str(s.accounts_server);
    if (!s.refresh_token || !dcOf(accounts)) throw new ConnectorError("this Zoho sign-in is not readable - sign in again", 401);
    const r = await token(f, accounts, { grant_type: "refresh_token", refresh_token: s.refresh_token });
    if (!r.access_token) throw new ConnectorError("Zoho did not renew the access", 401);
    return { token: str(r.access_token), expiresAt: expiry(r.expires_in) };
  },
};
