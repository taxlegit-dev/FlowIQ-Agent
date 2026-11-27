import { jwtVerify, SignJWT } from "jose";

export const SESSION_COOKIE = "fiq_session";
export const SESSION_HOURS = 12;
export type Role = "owner" | "checker" | "maker" | "viewer";
export type SessionClaims = { sub: string; tid: string; role: Role; sv: number };

const key = () => new TextEncoder().encode(process.env.SESSION_SECRET ?? "");

export async function signSession(c: SessionClaims): Promise<string> {
  return new SignJWT({ tid: c.tid, role: c.role, sv: c.sv })
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(c.sub)
    .setIssuedAt()
    .setExpirationTime(`${SESSION_HOURS}h`)
    .sign(key());
}

/** Signature and expiry only (Edge-safe). Server code re-checks the user and session version in the database. */
export async function readSession(token: string | undefined): Promise<SessionClaims | null> {
  if (!token || (process.env.SESSION_SECRET ?? "").length < 32) return null;
  try {
    const { payload } = await jwtVerify(token, key(), { algorithms: ["HS256"] });
    return { sub: String(payload.sub), tid: String(payload.tid), role: payload.role as Role, sv: Number(payload.sv) };
  } catch {
    return null;
  }
}
