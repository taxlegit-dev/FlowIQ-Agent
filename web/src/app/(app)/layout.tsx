import { can, requireUser } from "@/lib/auth";
import { db } from "@/lib/db";
import { Shell } from "@/components/shell/Shell";

export const dynamic = "force-dynamic";

export default async function AppLayout({ children }: { children: React.ReactNode }) {
  const u = await requireUser();
  const companies = await db()<{ id: string; name: string }[]>`
    select id, tally_name as name from companies where tenant_id = ${u.tenant_id} order by tally_name`;
  return (
    <Shell companies={companies} user={{ name: u.name, tenant: u.tenant_name, owner: can(u, "owner") }}>
      {children}
    </Shell>
  );
}
