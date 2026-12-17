import { NextRequest, NextResponse } from "next/server";
import { ACCESS_COOKIE, accessConfig, requestOrigin, validAccessToken } from "@/lib/test-access";

export function proxy(request: NextRequest) {
  const config = accessConfig();
  if (!config.enabled || validAccessToken(request.cookies.get(ACCESS_COOKIE)?.value)) return NextResponse.next();
  const login = new URL("/login", requestOrigin(request));
  login.searchParams.set("next", request.nextUrl.pathname + request.nextUrl.search);
  return NextResponse.redirect(login);
}

export const config = {
  matcher: ["/", "/home/:path*", "/projects/:path*", "/takeoffs/:path*", "/quantities/:path*"],
};
