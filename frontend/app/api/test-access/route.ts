import { NextRequest, NextResponse } from "next/server";
import { ACCESS_COOKIE, ACCESS_SECONDS, accessConfig, createAccessToken, credentialsMatch, requestOrigin, validAccessToken } from "@/lib/test-access";

export const dynamic = "force-dynamic";

function sameOrigin(request: NextRequest): boolean {
  return request.headers.get("origin") === requestOrigin(request);
}

function cookieOptions(request: NextRequest) {
  return { httpOnly: true, sameSite: "lax" as const, path: "/",
    secure: request.nextUrl.protocol === "https:" || request.headers.get("x-forwarded-proto") === "https" };
}

/** Nginx auth_request checks this endpoint before serving protected API routes. */
export function GET(request: NextRequest) {
  const { enabled, configured } = accessConfig();
  const allowed = !enabled || (configured && validAccessToken(request.cookies.get(ACCESS_COOKIE)?.value));
  return NextResponse.json({ authenticated: allowed, enabled }, { status: allowed ? 200 : 401,
    headers: { "Cache-Control": "no-store" } });
}

export async function POST(request: NextRequest) {
  if (!sameOrigin(request)) return NextResponse.json({ detail: "Request origin is not allowed." }, { status: 403 });
  const { enabled, configured } = accessConfig();
  if (!enabled || !configured) return NextResponse.json({ detail: "Testing login is not configured." }, { status: 503 });
  if (Number(request.headers.get("content-length")) > 1024) return NextResponse.json({ detail: "Request too large." }, { status: 413 });
  let body;
  try { body = await request.json(); } catch { return NextResponse.json({ detail: "Enter your login details." }, { status: 400 }); }
  if (!body || typeof body.username !== "string" || typeof body.password !== "string"
      || body.username.length > 200 || body.password.length > 200 || !credentialsMatch(body.username, body.password)) {
    return NextResponse.json({ detail: "The username or password is incorrect." }, { status: 401 });
  }
  const response = NextResponse.json({ ok: true }, { headers: { "Cache-Control": "no-store" } });
  response.cookies.set(ACCESS_COOKIE, createAccessToken(), { ...cookieOptions(request), maxAge: ACCESS_SECONDS });
  return response;
}

export function DELETE(request: NextRequest) {
  if (!sameOrigin(request)) return NextResponse.json({ detail: "Request origin is not allowed." }, { status: 403 });
  const response = NextResponse.json({ ok: true }, { headers: { "Cache-Control": "no-store" } });
  response.cookies.set(ACCESS_COOKIE, "", { ...cookieOptions(request), maxAge: 0 });
  return response;
}
