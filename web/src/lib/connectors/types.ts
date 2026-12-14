/** Third-party connectors: the catalogue entry every connector has, and the two sign-in styles they use.
 *  To add a connector: a definition + adapter here (one file), its fetcher in the agent (agent/flowiq_agent/connectors/<id>.py)
 *  and its block in the engine's config/connectors.yaml (Tally signals for suggestions, evidence types it produces). */

export type ConnectorDef = {
  id: string;                    // same id in the agent, the engine and here
  name: string;
  short: string;
  auth: "oauth" | "otp";
  adds: string[];                // what data it brings
  useCases: string[];            // use cases its data feeds
  benefit: string;               // why connect (shown with a suggestion)
  manual: string;                // how to get the same data without connecting
  notes?: string[];              // limits the owner should know
};

/** What a completed sign-in leaves: the secret (sealed before storing), what the owner sees, non-secret options. */
export type Grant = { secret: string; accountLabel: string; options: Record<string, unknown>; access?: Access };
export type Access = { token: string; expiresAt: Date; secret?: string };

export type Fetcher = typeof fetch;

export interface OAuthAdapter {
  kind: "oauth";
  configured(): boolean;
  authorizeUrl(state: string, redirectUri: string): string;
  exchange(params: URLSearchParams, redirectUri: string, f?: Fetcher): Promise<Grant>;
  refresh(secret: string, f?: Fetcher): Promise<Access>;
}

export interface OtpAdapter {
  kind: "otp";
  configured(): boolean;
  requestOtp(input: { gstin: string; username: string }, f?: Fetcher): Promise<{ ref: string }>;
  verifyOtp(input: { gstin: string; username: string; otp: string; ref: string }, f?: Fetcher): Promise<Grant>;
  /** One return of one month, as the provider hands it over; null when it is not filed / generated yet. */
  fetchReturn(secret: string, kind: "gstr2b" | "gstr1" | "gstr3b", period: string, f?: Fetcher): Promise<unknown | null>;
}

export class ConnectorError extends Error {
  /** Safe to show: never contains a token or company data. status: the provider's HTTP status when there was one. */
  constructor(message: string, public status = 0) {
    super(message);
  }
}

/** JSON over HTTPS with a time limit; the provider's error text is not passed on (it may echo a token). */
export async function call(f: Fetcher, url: string, init: RequestInit & { timeoutMs?: number } = {}): Promise<Record<string, unknown>> {
  if (!url.startsWith("https://")) throw new ConnectorError("only https addresses are used");
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), init.timeoutMs ?? 30_000);
  try {
    const r = await f(url, { ...init, signal: ctl.signal, cache: "no-store" });
    const text = await r.text();
    if (!r.ok) throw new ConnectorError(`the provider answered ${r.status}`, r.status);
    try {
      return text ? (JSON.parse(text) as Record<string, unknown>) : {};
    } catch {
      throw new ConnectorError("the provider's answer was not readable");
    }
  } catch (e) {
    if (e instanceof ConnectorError) throw e;
    throw new ConnectorError(e instanceof Error && e.name === "AbortError" ? "the provider did not answer in time" : "the provider could not be reached");
  } finally {
    clearTimeout(t);
  }
}

export const str = (v: unknown) => (typeof v === "string" ? v : v == null ? "" : String(v));
export const expiry = (seconds: unknown, fallbackS = 3000) => new Date(Date.now() + (Number(seconds) > 0 ? Number(seconds) : fallbackS) * 1000);
