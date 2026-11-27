import Link from "next/link";
import { requireUser } from "@/lib/auth";
import { db } from "@/lib/db";
import { RunButton } from "@/components/RunButton";
import { AutoRefresh } from "@/components/AutoRefresh";
import { PageHead } from "@/components/shell/Shell";
import { ACTIVE, JOB_LABEL, fmtD } from "@/components/company/model";

type Row = { id: string; tally_name: string; enabled: boolean; preview_only: boolean; agent_name: string | null; tally_ok: boolean | null; last_seen: string | null;
  online: boolean | null; status: string | null; mode: string | null; summary: Record<string, number> | null; error: string | null; updated_at: string | null; last_done: string | null };

export default async function Dashboard() {
  const u = await requireUser();
  const rows = await db()<Row[]>`
    select c.id, c.tally_name, c.enabled, c.preview_only, a.name as agent_name, (a.tally->>'ok')::boolean as tally_ok, a.last_seen_at::text as last_seen,
           a.last_seen_at > now() - interval '3 minutes' as online,
           j.status, j.mode, d.summary, j.error, j.updated_at::text as updated_at,
           (select max(updated_at)::text from jobs where company_id = c.id and status = 'done') as last_done
    from companies c left join agents a on a.id = c.agent_id and a.revoked_at is null
    left join lateral (select status, mode, error, updated_at from jobs where company_id = c.id order by created_at desc limit 1) j on true
    -- counts come from the latest finished run, so a run in progress or a failed run does not blank the tiles
    left join lateral (select summary from jobs where company_id = c.id and status = 'done' and summary is not null order by created_at desc limit 1) d on true
    where c.tenant_id = ${u.tenant_id} order by c.tally_name`;

  const busy = rows.some((r) => r.status && ACTIVE.includes(r.status));
  const canRun = u.role !== "viewer" && u.role !== "maker";
  const needs = rows.reduce((s, r) => s + (Number(r.summary?.to_approve) || 0), 0);

  return (
    <>
      <AutoRefresh active={true} intervalMs={busy ? 2500 : 15000} />
      <PageHead title="All companies" sub={`${rows.length} compan${rows.length === 1 ? "y" : "ies"}${needs ? ` · ${needs} action${needs === 1 ? "" : "s"} waiting for your approval` : ""}`} />
      {!rows.length && (
        <div className="notice"><span>
          No companies yet. Install the FlowIQ Agent on the PC (or server) that runs TallyPrime, connect it to this account,
          and select your companies. See <Link href="/connections">Connections</Link>.</span>
        </div>
      )}
      {rows.length > 0 && (
        <div className="cogrid">
          {rows.map((r) => {
            const active = r.status && ACTIVE.includes(r.status);
            const st = active ? <span className="st wait">{r.mode === "recheck" ? "Re-checking" : r.mode === "evidence" ? "Reading documents" : "Running"} · {JOB_LABEL[r.status!] ?? r.status}</span>
              : r.status === "failed" ? <span className="st err" title={r.error ?? ""}>Last run failed</span>
              : r.last_done ? <span className="st closed">Up to date · {fmtD(r.last_done)}</span> : <span className="st info">Never run</span>;
            return (
              <div key={r.id} className="cotile">
                <div className="cohead">
                  <Link href={`/companies/${r.id}`} className="coname">{r.tally_name}</Link>
                  {!r.enabled && <span className="pill warn">daily run off</span>}
                  {r.preview_only && <span className="pill">preview only</span>}
                </div>
                <div>{st}</div>
                <div className="cofigs">
                  <div><span>Open issues</span><b>{r.summary?.open ?? "—"}</b></div>
                  <div className={r.summary?.to_approve ? "you" : ""}><span>To approve</span><b>{r.summary?.to_approve ?? "—"}</b></div>
                  <div><span>Closed</span><b>{r.summary?.closed ?? "—"}</b></div>
                  {r.summary && r.summary.open === undefined && <div className="sub" style={{ gridColumn: "1 / -1" }}>Counts appear after the next run.</div>}
                </div>
                <div className="sub">
                  {r.agent_name ? <>Agent <b>{r.agent_name}</b> {r.online ? "online" : "offline"} · {r.tally_ok ? "Tally connected" : <span className="err">Tally not reachable</span>}</>
                    : <span className="err">No agent connected</span>}
                </div>
                {r.status === "failed" && r.error && <div className="err sub">{r.error}</div>}
                <div className="btns">
                  <Link className="btn sm" href={`/companies/${r.id}`}>Open</Link>
                  {canRun && r.agent_name && <RunButton companyId={r.id} />}
                </div>
              </div>);
          })}
        </div>
      )}
    </>
  );
}
