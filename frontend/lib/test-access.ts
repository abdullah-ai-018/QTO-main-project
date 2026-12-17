import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";

/** Temporary single-account testing gate. The API still uses its existing owner account. */
export const ACCESS_COOKIE = "qto-test-access";
export const ACCESS_SECONDS = 8 * 60 * 60;

/** Nginx supplies Host and X-Forwarded-Proto, including HTTPS and non-default test ports. */
export function requestOrigin(request: { url: string; headers: { get(name: string): string | null } }): string {
  const url = new URL(request.url);
  const forwarded = request.headers.get("x-forwarded-proto")?.split(",")[0].trim();
  const protocol = forwarded === "https" || forwarded === "http" ? `${forwarded}:` : url.protocol;
  return `${protocol}//${request.headers.get("host") || url.host}`;
}

export function accessConfig() {
  const enabled = process.env.TEST_LOGIN_ENABLED === "true";
  const username = process.env.TEST_LOGIN_USERNAME || "";
  const password = process.env.TEST_LOGIN_PASSWORD || "";
  const secret = process.env.TEST_LOGIN_SECRET || "";
  return { enabled, username, password, secret, configured: !!username && !!password && secret.length >= 32 };
}

function equal(left: string, right: string): boolean {
  const a = Buffer.from(left), b = Buffer.from(right);
  return a.length === b.length && timingSafeEqual(a, b);
}

export function credentialsMatch(username: string, password: string): boolean {
  const config = accessConfig();
  return config.configured && equal(username, config.username) && equal(password, config.password);
}

function signature(payload: string): string {
  const { secret, username, password } = accessConfig();
  return createHmac("sha256", secret).update(JSON.stringify([username, password, payload])).digest("base64url");
}

export function createAccessToken(now = Date.now()): string {
  if (!accessConfig().configured) throw new Error("Testing login is not configured");
  const payload = `${Math.floor(now / 1000) + ACCESS_SECONDS}.${randomBytes(24).toString("base64url")}`;
  return `${payload}.${signature(payload)}`;
}

export function validAccessToken(token: string | undefined, now = Date.now()): boolean {
  if (!accessConfig().configured || !token || token.length > 200) return false;
  const parts = token.split(".");
  if (parts.length !== 3 || !/^\d+$/.test(parts[0]) || !/^[A-Za-z0-9_-]{32}$/.test(parts[1])) return false;
  const expiry = Number(parts[0]), seconds = Math.floor(now / 1000);
  return expiry > seconds && expiry <= seconds + ACCESS_SECONDS && equal(parts[2], signature(`${parts[0]}.${parts[1]}`));
}

export function safeDestination(value: string | null | undefined): string {
  if (typeof value !== "string" || !/^\/(?:home|projects|takeoffs|quantities)(?:[/?#]|$)/.test(value)
      || value.includes("\\") || /[\x00-\x1f]/.test(value)) return "/home";
  return value;
}
