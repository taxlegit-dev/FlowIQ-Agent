import { PageHead } from "@/components/shell/Shell";
import Link from "next/link";
import { can, requireUser } from "@/lib/auth";
import { EVIDENCE_LABELS, USE_CASES } from "@/lib/catalogue";
import { db } from "@/lib/db";
import { RevokeButton } from "@/components/RevokeButton";
import { AutoRefresh } from "@/components/AutoRefresh";
import { ConnectorsCard } from "@/components/connections/ConnectorsCard";

type Tally = { configured?: boolean; mode?: string; host?: string; port?: number; ok?: boolean; code?: string; message?: string; open_companies?: string[]; checked_at?: string };
type Agent = { id: string; name: string; version: string | null; os: string | null; tally: Tally; last_seen: string | null; online: boolean };

export default async function Connections() {
  const u = await requireUser();
  const sql = db();
  const agents = await sql<Agent[]>`
    select id, name, version, os, tally, last_seen_at::text as last_seen, coalesce(last_seen_at > now() - interval '3 minutes', false) as online
    from agents where tenant_id = ${u.tenant_id} and revoked_at is null order by created_at`;
  const companies = await sql<{ id: string; tally_name: string; active: string[]; sources: string[] }[]>`
    select c.id, c.tally_name,
      coalesce(array(select uc_id from company_usecases where company_id = c.id and active order by uc_id), '{}') as active,
      coalesce(array(select label from sources where company_id = c.id order by label), '{}') as sources
    from companies c where c.tenant_id = ${u.tenant_id} order by c.tally_name`;
  return (
    <>
      <AutoRefresh active={true} intervalMs={10000} />
      <PageHead title="Connections" sub="FlowIQ agents on your Tally PCs, connected marketplaces and portals, and what each company can use" />
      <ConnectorsCard tenantId={u.tenant_id} isOwner={can(u, "owner")} canRun={can(u, "checker")} />
      <div className="card">
        <h2>FlowIQ Agents and TallyPrime</h2>
        <p className="mute">The agent runs on the PC or server with TallyPrime. Tally data, actions and reports stay on that machine.
          {can(u, "owner") && <> To add one: install the agent, open its setup page, choose <b>Connect this computer</b>, then approve the code at <Link href="/device">/device</Link>.</>}</p>
        {!agents.length ? <p>No agent connected yet.</p> : (
          <table>
            <thead><tr><th>Agent</th><th>Tally connection</th><th>Companies open in Tally</th><th>Last seen</th><th /></tr></thead>
            <tbody>{agents.map((a) => (
              <tr key={a.id}>
                <td>{a.name}<div className="mute">{a.os} · v{a.version ?? "?"}</div><span className={`pill ${a.online ? "ok" : "err"}`}>{a.online ? "online" : "offline"}</span></td>
                <td>{a.tally?.configured ? (<>
                  <b>{a.tally.mode === "server" ? "Server" : "Local"}</b> {a.tally.host}:{a.tally.port}{" "}
                  <span className={`pill ${a.tally.ok ? "ok" : "err"}`}>{a.tally.ok ? "connected" : (a.tally.code ?? "not reachable")}</span>
                  {!a.tally.ok && a.tally.message && <div className="mute err">{a.tally.message}</div>}
                  <div className="mute">checked {a.tally.checked_at?.replace("T", " ") ?? "—"}</div></>) : <span className="warn">Not set up: open the agent setup page</span>}</td>
                <td className="mute">{(a.tally?.open_companies ?? []).join(", ") || "—"}</td>
                <td className="mute">{a.last_seen?.slice(0, 16) ?? "never"}</td>
                <td>{can(u, "owner") && <RevokeButton agentId={a.id} />}</td>
              </tr>))}</tbody>
          </table>
        )}
      </div>
      <div className="card">
        <h2>Documents each active use case needs</h2>
        <p className="mute">Add folders (local or network) in the agent&apos;s setup page. Gmail, Google Drive and Microsoft 365 connectors are added as they pass Google / Microsoft app verification.</p>
        <table>
          <thead><tr><th>Company</th><th>Active use case</th><th>Documents used</th><th>Folders connected</th></tr></thead>
          <tbody>{companies.flatMap((c) => c.active.map((uc, i) => {
            const meta = USE_CASES.find((x) => x.id === uc);
            return (
              <tr key={`${c.id}${uc}`}>
                <td>{i === 0 ? <Link href={`/companies/${c.id}`}>{c.tally_name}</Link> : ""}</td>
                <td>{uc} {meta?.name}</td>
                <td className="mute">{meta?.evidence.map((e) => EVIDENCE_LABELS[e] ?? e).join(", ")}</td>
                <td>{i === 0 ? (c.sources.length ? c.sources.join(", ") : <span className="warn">none yet</span>) : ""}</td>
              </tr>);
          }))}</tbody>
        </table>
        <p className="mute">What is actually missing for each check (from the company&apos;s own Tally data and documents) is shown on the company&apos;s Overview.</p>
      </div>
    </>
  );
}
