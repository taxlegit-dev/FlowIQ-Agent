import "server-only";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { db } from "./db";
import { readSession, type Role, SESSION_COOKIE, SESSION_HOURS, signSession } from "./session";

export type User = { id: string; tenant_id: string; email: string; name: string; role: Role; tenant_name: string };

const RANK: Record<Role, number> = { viewer: 0, maker: 1, checker: 2, owner: 3 };

/** The signed-in user, verified against the database (revoked sessions and deleted users are rejected). */
export async function currentUser(): Promise<User | null> {
  const s = await readSession((await cookies()).get(SESSION_COOKIE)?.value);
  if (!s) return null;
  const [u] = await db()<(User & { session_version: number })[]>`
    select u.id, u.tenant_id, u.email, u.name, u.role, u.session_version, t.name as tenant_name
    from users u join tenants t on t.id = u.tenant_id where u.id = ${s.sub} and u.tenant_id = ${s.tid}`;
  if (!u || u.session_version !== s.sv) return null;
  return { id: u.id, tenant_id: u.tenant_id, email: u.email, name: u.name, role: u.role, tenant_name: u.tenant_name };
}

export async function requireUser(min: Role = "viewer"): Promise<User> {
  const u = await currentUser();
  if (!u) redirect("/login");
  if (RANK[u.role] < RANK[min]) throw new Error("You do not have permission for this action.");
  return u;
}

export const can = (u: User, min: Role) => RANK[u.role] >= RANK[min];

export async function startSession(u: { id: string; tenant_id: string; role: Role; session_version: number }) {
  const token = await signSession({ sub: u.id, tid: u.tenant_id, role: u.role, sv: u.session_version });
  (await cookies()).set(SESSION_COOKIE, token, {
    httpOnly: true, secure: process.env.NODE_ENV === "production", sameSite: "lax", path: "/", maxAge: SESSION_HOURS * 3600,
  });
}

export async function endSession() {
  (await cookies()).delete(SESSION_COOKIE);
}
