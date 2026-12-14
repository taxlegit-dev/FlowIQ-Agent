import Link from "next/link";
import { CONNECTORS, suggestionText } from "@/lib/connectors";
import { db } from "@/lib/db";

/** On a company's page: the connections FlowIQ recommends after reading its Tally data (shown until connected or "Not now"). */
export async function SuggestionBanner({ companyId, tenantId }: { companyId: string; tenantId: string }) {
  const rows = await db()<{ provider: string; strength: string; vouchers: number; months_without_gstr2b: number }[]>`
    select s.provider, s.strength, s.vouchers, s.months_without_gstr2b from connection_suggestions s
    where s.company_id = ${companyId} and s.tenant_id = ${tenantId} and s.dismissed_at is null and s.strength = 'recommended'
      and not exists (select 1 from connections x where x.company_id = s.company_id and x.provider = s.provider and x.status in ('connected', 'error'))`;
  if (!rows.length) return null;
  return (
    <div className="notice warn">
      <h2>Complete the analysis: {rows.map((r) => CONNECTORS.find((c) => c.def.id === r.provider)?.def.short ?? r.provider).join(", ")}</h2>
      {rows.map((r) => <p key={r.provider} className="mute">{suggestionText(r)}</p>)}
      <p className="mute">Connect it on the company&apos;s PC: FlowIQ Agent setup page &gt; Connections (the sign-in and the data stay on that PC).</p>
      <Link className="btn" href={`/connections?company=${companyId}#co-${companyId}`}>Review</Link>
    </div>
  );
}
