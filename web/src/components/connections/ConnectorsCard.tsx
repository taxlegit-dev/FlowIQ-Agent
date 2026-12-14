import Link from "next/link";
import { CONNECTORS, suggestionText } from "@/lib/connectors";
import { db } from "@/lib/db";
import { ConnectorControls } from "./ConnectorControls";

type Conn = { company_id: string; provider: string; status: string; mode: string; account_label: string | null; last_fetch_at: string | null;
              last_files: number | null; last_error: string | null; options: Record<string, unknown> };
type Sugg = { company_id: string; provider: string; strength: string; vouchers: number; months_without_gstr2b: number; blocked_use_cases: string[] };
const STATUS: Record<string, [string, string]> = { connected: ["ok", "connected"], error: ["err", "last fetch failed"], expired: ["err", "sign-in expired"] };

/** Marketplaces and government portals, per company: what is connected (as the agent reports it), what FlowIQ suggests
 *  connecting and why. Connecting itself happens in the FlowIQ agent on the PC, which keeps the sign-in. */
export async function ConnectorsCard({ tenantId, isOwner, canRun, only }: { tenantId: string; isOwner: boolean; canRun: boolean; only?: string }) {
  const sql = db();
  const companies = await sql<{ id: string; tally_name: string; active: string[] }[]>`
    select c.id, c.tally_name, coalesce(array(select uc_id from company_usecases where company_id = c.id and active), '{}') as active
    from companies c where c.tenant_id = ${tenantId} and (${only ?? null}::uuid is null or c.id = ${only ?? null}::uuid) order by c.tally_name`;
  const conns = await sql<Conn[]>`select company_id, provider, status, mode, account_label, last_fetch_at::text, last_files, last_error, options
                                  from connections where tenant_id = ${tenantId}`;
  const sugg = await sql<Sugg[]>`select company_id, provider, strength, vouchers, months_without_gstr2b, blocked_use_cases
                                 from connection_suggestions where tenant_id = ${tenantId} and dismissed_at is null`;
  return (
    <div className="card">
      <h2>Marketplaces and government portals</h2>
      <p className="mute">FlowIQ reads Tally first. When the books show a company sells on a marketplace, or carries GST credit with no GSTR-2B, it suggests
        connecting that platform - only then. Accounts are connected in the FlowIQ agent on the company&apos;s PC (its setup page &gt; Connections),
        with <b>Sign in with FlowIQ</b> or the company&apos;s own app keys. The sign-in is kept encrypted on that PC and the platform&apos;s data is
        fetched there and stays there, like the Tally data; this page shows each connection&apos;s status.</p>
      {!companies.length ? <p>No company yet.</p> : companies.map((c) => (
        <div key={c.id} id={`co-${c.id}`} style={{ marginTop: 12 }}>
          <h3><Link href={`/companies/${c.id}`}>{c.tally_name}</Link></h3>
          <table>
            <thead><tr><th>Platform</th><th>Status</th><th>Why / what it adds</th><th /></tr></thead>
            <tbody>{CONNECTORS.map(({ def }) => {
              const x = conns.find((k) => k.company_id === c.id && k.provider === def.id);
              const s = sugg.find((k) => k.company_id === c.id && k.provider === def.id);
              const live = !!x;
              const off = def.useCases.filter((u) => !c.active.includes(u));
              if (!live && !s && only) return null;
              const [pill, label] = live ? (STATUS[x!.status] ?? ["", x!.status]) : s ? [s.strength === "recommended" ? "warn" : "", s.strength === "recommended" ? "suggested" : "optional"] : ["", "not needed so far"];
              return (
                <tr key={def.id}>
                  <td><b>{def.short}</b><div className="mute">{live ? `${x!.account_label ?? ""} · ${x!.mode === "own" ? "own app" : "signed in with FlowIQ"}` : def.name}</div></td>
                  <td><span className={`pill ${pill}`}>{label}</span>
                    {live && <div className="mute">{x!.last_fetch_at ? `fetched ${x!.last_fetch_at.slice(0, 16)}${x!.last_files ? ` · ${x!.last_files} files` : ""}` : "not fetched yet"}</div>}
                    {live && x!.last_error && <div className="mute err">{x!.last_error}</div>}
                    {live && def.id === "gst_portal" && typeof x!.options?.session_expires_at === "string" && <div className="mute">session until {String(x!.options.session_expires_at).slice(0, 10)}</div>}</td>
                  <td className="mute">{s && !live ? suggestionText(s) : def.benefit}
                    <div>Adds: {def.adds.join(", ")}. Checks: {def.useCases.join(", ")}{off.length ? ` (${off.join(", ")} off)` : ""}.</div>
                    {s?.blocked_use_cases?.length ? <div className="warn">Waiting for this data: {s.blocked_use_cases.join(", ")}</div> : null}
                    {(def.notes ?? []).map((n) => <div key={n}>{n}</div>)}
                    {!live && <div>Without connecting: {def.manual}</div>}</td>
                  <td><ConnectorControls companyId={c.id} provider={def.id} status={live ? x!.status : null}
                    isOwner={isOwner} canRun={canRun} checksOff={off} suggested={!!s} short={def.short} /></td>
                </tr>);
            })}</tbody>
          </table>
        </div>))}
    </div>
  );
}
