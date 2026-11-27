"use server";
import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { z } from "zod";
import { endSession, startSession } from "@/lib/auth";
import { hashPassword, verifyPassword } from "@/lib/crypto";
import { db } from "@/lib/db";
import { env } from "@/lib/env";
import { HttpError, rateLimit } from "@/lib/http";
import type { Role } from "@/lib/session";

export type FormState = { error?: string } | undefined;
const Password = z.string().min(12, "Use at least 12 characters").max(200);
const safeNext = (n: FormDataEntryValue | null) => (typeof n === "string" && n.startsWith("/") && !n.startsWith("//") ? n : "/dashboard");
const ip = async () => ((await headers()).get("x-forwarded-for") ?? "").split(",")[0]?.trim() || "unknown";

export async function signup(_: FormState, f: FormData): Promise<FormState> {
  if (env().SIGNUP_ENABLED !== "true") return { error: "Sign-up is by invitation only." };
  const r = z.object({
    company: z.string().trim().min(2).max(120), name: z.string().trim().min(2).max(120), email: z.string().trim().toLowerCase().email().max(200), password: Password,
  }).safeParse(Object.fromEntries(f));
  if (!r.success) return { error: r.error.issues[0]?.message ?? "Check the form" };
  try { await rateLimit(`signup:${await ip()}`, 5, 3600); } catch (e) { return { error: (e as HttpError).message }; }
  const hash = await hashPassword(r.data.password);
  let user: { id: string; tenant_id: string; role: Role; session_version: number } | undefined;
  try {
    user = await db().begin(async (sql) => {
      const [t] = await sql<{ id: string }[]>`insert into tenants (name) values (${r.data.company}) returning id`;
      const [u] = await sql<{ id: string; tenant_id: string; role: Role; session_version: number }[]>`
        insert into users (tenant_id, email, name, password_hash, role) values (${t!.id}, ${r.data.email}, ${r.data.name}, ${hash}, 'owner')
        returning id, tenant_id, role, session_version`;
      return u;
    });
  } catch {
    return { error: "An account with this email already exists." };
  }
  await startSession(user!);
  redirect("/dashboard");
}

export async function login(_: FormState, f: FormData): Promise<FormState> {
  const email = String(f.get("email") ?? "").trim().toLowerCase().slice(0, 200);
  const password = String(f.get("password") ?? "").slice(0, 200);
  try { await rateLimit(`login:${await ip()}`, 20, 900); } catch (e) { return { error: (e as HttpError).message }; }
  const [u] = await db()<{ id: string; tenant_id: string; role: Role; session_version: number; password_hash: string; locked: boolean }[]>`
    select id, tenant_id, role, session_version, password_hash, coalesce(locked_until > now(), false) as locked from users where email = ${email}`;
  if (u?.locked) return { error: "Too many failed attempts. Try again in 15 minutes." };
  const ok = u ? await verifyPassword(password, u.password_hash) : await verifyPassword(password, "scrypt$32768$8$1$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=");
  if (!u || !ok) {
    if (u) await db()`update users set failed_logins = failed_logins + 1,
                      locked_until = case when failed_logins + 1 >= 8 then now() + interval '15 minutes' else locked_until end where id = ${u.id}`;
    return { error: "Email or password is not correct." };
  }
  await db()`update users set failed_logins = 0, locked_until = null, last_login_at = now() where id = ${u.id}`;
  await startSession(u);
  redirect(safeNext(f.get("next")));
}

export async function logout() {
  await endSession();
  redirect("/login");
}
