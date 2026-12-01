import { NextResponse, type NextRequest } from "next/server";

/**
 * Optimistic route guard (Next.js 16 "proxy", formerly middleware).
 *
 * Auth cookies are httpOnly and scoped to /api, so pages can't see them. The readable
 * sm_csrf cookie exists exactly while a session exists, so it's used as a hint to send
 * signed-out visitors to /login. Real authorisation is always enforced by the API.
 */
export function proxy(request: NextRequest) {
  if (request.cookies.has("sm_csrf")) return NextResponse.next();
  const url = request.nextUrl.clone();
  const next = `${request.nextUrl.pathname}${request.nextUrl.search}`;
  url.pathname = "/login";
  url.search = next && next !== "/" ? `?next=${encodeURIComponent(next)}` : "";
  return NextResponse.redirect(url);
}

export const config = {
  matcher: [
    "/dashboard/:path*",
    "/inventory/:path*",
    "/suppliers/:path*",
    "/procurement/:path*",
    "/forecasting/:path*",
    "/simulator/:path*",
    "/production/:path*",
    "/copilot/:path*",
    "/analytics/:path*",
    "/settings/:path*",
  ],
};
