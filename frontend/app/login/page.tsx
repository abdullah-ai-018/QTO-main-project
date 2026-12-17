import type { Metadata } from "next";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { ACCESS_COOKIE, accessConfig, safeDestination, validAccessToken } from "@/lib/test-access";
import LoginForm from "./LoginForm";
import "./login.css";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Sign in | Contractorlist Pro", robots: { index: false, follow: false } };

export default async function LoginPage({ searchParams }: { searchParams: Promise<{ next?: string }> }) {
  const config = accessConfig();
  const destination = safeDestination((await searchParams).next);
  if (config.enabled && validAccessToken((await cookies()).get(ACCESS_COOKIE)?.value)) redirect(destination);
  return <LoginForm username={config.enabled ? config.username : ""} password={config.enabled ? config.password : ""}
    configured={config.enabled && config.configured} destination={destination} />;
}
