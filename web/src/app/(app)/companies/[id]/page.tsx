import { notFound } from "next/navigation";
import { z } from "zod";
import { can, requireUser } from "@/lib/auth";
import { USE_CASES } from "@/lib/catalogue";
import { db } from "@/lib/db";
import { CompanyClient } from "@/components/CompanyClient";
import { SuggestionBanner } from "@/components/connections/SuggestionBanner";

export default async function Company({ params }: { params: Promise<{ id: string }> }) {
  const u = await requireUser();
  const { id } = await params;
  if (!z.string().uuid().safeParse(id).success) notFound();
  const sql = db();
  const [c] = await sql<{ id: string; tally_name: string; enabled: boolean; preview_only: boolean; run_time: string; timezone: string; tally_write: boolean; has_agent: boolean }[]>`
    select id, tally_name, enabled, preview_only, to_char(run_time, 'HH24:MI') as run_time, timezone, tally_write, agent_id is not null as has_agent
    from companies where id = ${id} and tenant_id = ${u.tenant_id}`;
  if (!c) notFound();
  const ucs = await sql<{ uc_id: string; active: boolean }[]>`select uc_id, active from company_usecases where company_id = ${id}`;
  const jobs = await sql<{ id: string; mode: string; status: string; sync: boolean; summary: Record<string, unknown>; error: string | null; created_at: string; updated_at: string }[]>`
    select id, mode, status, sync, summary, error, created_at::text, updated_at::text
    from jobs where company_id = ${id} order by created_at desc limit 10`;
  const [t] = await sql<{ min_confidence: number; drop_amount: number }[]>`
    select review_min_confidence::float8 as min_confidence, review_drop_amount::float8 as drop_amount from tenants where id = ${u.tenant_id}`;
  const active = Object.fromEntries(ucs.map((x) => [x.uc_id, x.active]));
  return (
    <>
      <SuggestionBanner companyId={c.id} tenantId={u.tenant_id} />
      <CompanyClient company={c} jobs={jobs} role={u.role} canApprove={can(u, "checker")} isOwner={can(u, "owner")}
        useCases={USE_CASES.map((x) => ({ ...x, active: !!active[x.id] }))}
        policy={t ?? { min_confidence: 0.7, drop_amount: 100000 }} />
    </>
  );
}
