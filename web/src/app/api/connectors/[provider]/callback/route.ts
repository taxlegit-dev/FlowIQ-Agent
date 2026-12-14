import { audit } from "@/lib/audit";
import { completeSignin } from "@/lib/connectors";
import { ConnectorError } from "@/lib/connectors/types";
import { HttpError } from "@/lib/http";

const esc = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const page = (ok: boolean, text: string) => new Response(
  `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>FlowIQ</title>
<style>body{font:16px/1.5 system-ui,Segoe UI,Arial,sans-serif;background:#F8FAFC;color:#111827;display:grid;place-items:center;min-height:100vh;margin:0}
div{background:#fff;border:1px solid #E5E7EB;border-radius:12px;padding:28px 32px;max-width:460px}h1{font-size:19px;margin:0 0 8px;color:${ok ? "#16A34A" : "#DC2626"}}</style>
</head><body><div><h1>${ok ? "Connected" : "Not connected"}</h1><p>${esc(text)}</p></div></body></html>`,
  { status: ok ? 200 : 400, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'" } });

/** The platform sends the seller back here after approving FlowIQ's app ("Sign in with FlowIQ", started in the agent). The code
 *  is swapped for the sign-in, which waits here sealed for a few minutes until the agent on the client's PC collects it. */
export async function GET(req: Request, ctx: { params: Promise<{ provider: string }> }) {
  const { provider } = await ctx.params;
  try {
    const r = await completeSignin(provider, new URL(req.url).searchParams);
    await audit(r.tenant_id, "platform", "connector.signin_completed", `${r.company_key}:${provider}`);
    return page(true, "The account is connected. You can close this tab - the FlowIQ agent on your PC keeps the sign-in and starts fetching the data.");
  } catch (e) {
    if (!(e instanceof HttpError || e instanceof ConnectorError)) console.error("connector callback", e instanceof Error ? e.name : e);
    return page(false, e instanceof HttpError || e instanceof ConnectorError ? e.message : "The connection could not be completed. Start it again in the FlowIQ agent.");
  }
}
