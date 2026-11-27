import { NextResponse, type NextRequest } from "next/server";
import { readSession, SESSION_COOKIE } from "@/lib/session";

/** Pages behind sign-in. API routes authenticate themselves (agent bearer token, cron secret, webhook token). */
export async function middleware(req: NextRequest) {
  const ok = await readSession(req.cookies.get(SESSION_COOKIE)?.value);
  if (ok) return NextResponse.next();
  const url = new URL("/login", req.url);
  url.searchParams.set("next", req.nextUrl.pathname + req.nextUrl.search);
  return NextResponse.redirect(url);
}

export const config = { matcher: ["/dashboard/:path*", "/companies/:path*", "/connections/:path*", "/device/:path*", "/settings/:path*"] };
