import { requireUser } from "@/lib/auth";
import { db } from "@/lib/db";
import { SettingsClient } from "@/components/SettingsClient";

export default async function Settings() {
  const u = await requireUser("owner");
  const sql = db();
  const [t] = await sql<{ review_min_confidence: string; review_drop_amount: string; sender_name: string | null; sender_email: string | null; reply_to: string | null; plan: string }[]>`
    select review_min_confidence, review_drop_amount, sender_name, sender_email, reply_to, plan from tenants where id = ${u.tenant_id}`;
  const users = await sql<{ id: string; email: string; name: string; role: string; last_login_at: string | null }[]>`
    select id, email, name, role, last_login_at::text from users where tenant_id = ${u.tenant_id} order by created_at`;
  const auditRows = await sql<{ at: string; actor: string; event: string; ref: string | null }[]>`
    select at::text, actor, event, ref from audit_events where tenant_id = ${u.tenant_id} order by at desc limit 50`;
  return <SettingsClient tenant={{ ...t!, review_min_confidence: Number(t!.review_min_confidence), review_drop_amount: Number(t!.review_drop_amount) }}
    users={users} audit={auditRows} me={u.id} />;
}
