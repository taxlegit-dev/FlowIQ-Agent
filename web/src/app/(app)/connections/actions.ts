"use server";
import { revalidatePath } from "next/cache";
import { z } from "zod";
import { audit } from "@/lib/audit";
import { requireUser } from "@/lib/auth";
import { connector } from "@/lib/connectors";
import { ConnectorError } from "@/lib/connectors/types";
import { db } from "@/lib/db";
import { HttpError } from "@/lib/http";
import { enqueue } from "@/lib/jobs";

type Result<T = unknown> = { ok: true; data: T } | { ok: false; error: string };

async function safe<T>(fn: () => Promise<T>): Promise<Result<T>> {
  try {
    return { ok: true, data: await fn() };
  } catch (e) {
    if (e instanceof HttpError || e instanceof ConnectorError || e instanceof z.ZodError || (e instanceof Error && e.message.startsWith("You do not")))
      return { ok: false, error: e instanceof z.ZodError ? (e.issues[0]?.message ?? "invalid input") : e.message };
    console.error("connector action failed", e instanceof Error ? e.name : e);
    return { ok: false, error: "Something went wrong. Please try again." };
  }
}

const Id = z.string().uuid();
const Provider = z.string().regex(/^[a-z][a-z0-9_]{1,30}$/);

async function company(tenantId: string, companyId: string) {
  const [c] = await db()<{ id: string }[]>`select id from companies where id = ${Id.parse(companyId)} and tenant_id = ${tenantId}`;
  if (!c) throw new HttpError(404, "company not found");
  return c.id;
}

const done = () => { revalidatePath("/connections"); revalidatePath("/dashboard"); };

/** Accounts are connected, kept and disconnected in the FlowIQ agent on the client's PC (FlowIQ Agent > Connections). From the
 *  web app: fetch now (a run, with a Tally read, in which the agent fetches its connected accounts), switch on the checks a
 *  connector feeds, and hide a suggestion. */

/** Fetch the company's connected accounts (and read Tally) now. */
async function fetchNow(tenantId: string, companyId: string, by: string) {
  try {
    const r = await enqueue(tenantId, companyId, "on_demand", by);
    return r.existing ? "after_current_run" : "started";
  } catch {
    return "not_started";
  }
}

export async function fetchConnectionsNow(companyId: string) {
  return safe(async () => {
    const u = await requireUser("checker");
    const cid = await company(u.tenant_id, companyId);
    const run = await fetchNow(u.tenant_id, cid, u.id);
    done();
    return { run };
  });
}

/** Switch on the use cases a connector's data feeds (the owner's choice; the run that follows uses them). */
export async function switchOnConnectorChecks(companyId: string, provider: string) {
  return safe(async () => {
    const u = await requireUser("owner");
    const cid = await company(u.tenant_id, companyId);
    const c = connector(Provider.parse(provider));
    for (const uc of c.def.useCases)
      await db()`insert into company_usecases (company_id, uc_id, active, changed_by) values (${cid}, ${uc}, true, ${u.id})
                 on conflict (company_id, uc_id) do update set active = true, changed_by = excluded.changed_by, changed_at = now()`;
    await audit(u.tenant_id, u.email, "usecase.on_for_connector", `${cid}:${provider}`);
    revalidatePath(`/companies/${cid}`);
    done();
    return { switched_on: c.def.useCases };
  });
}

export async function dismissSuggestion(companyId: string, provider: string) {
  return safe(async () => {
    const u = await requireUser("checker");
    const cid = await company(u.tenant_id, companyId);
    await db()`update connection_suggestions set dismissed_at = now() where company_id = ${cid} and provider = ${Provider.parse(provider)}`;
    revalidatePath(`/companies/${cid}`);
    done();
    return {};
  });
}
