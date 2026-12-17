"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { User } from "@/lib/types";
import "./shell-light.css";

/** Brand mark: kept for any caller importing Logo. */
export function Logo({ size = 26 }: { size?: number; light?: boolean }) {
  return <img src="/assistant-logo-cl.png" alt="Contractors List" height={size} style={{ display: "block", height: size, width: "auto" }} />;
}

/** App frame: clean white/black/yellow topbar with ContractorsList brand and logout. */
export default function AppShell({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  useEffect(() => {
    api<User>("/auth/me").then(setUser).catch(() => {});
  }, []);
  const initials = (user?.name || user?.email || "?").split(/[\s@.]/).filter(Boolean).slice(0, 2).map((s) => s[0]).join("").toUpperCase();

  async function logout() {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch {
      /* redirect regardless */
    }
    window.location.href = "/login";
  }

  return (
    <div className="shell cl-light">
      <header className="topbar">
        <Link href="/" className="topbar-brand" title="New project" aria-label="Contractors List, new project">
          <img className="brand-mark" src="/assistant-logo-cl.png" alt="" />
          <span className="brand-name">CONTRACTORS<b>LIST</b><small>AI Quantity Takeoff</small></span>
        </Link>
        <nav className="topbar-nav" aria-label="Main">
          <Link href="/">New project</Link>
        </nav>
        <span className="spacer" />
        {user && (
          <>
            <span className="avatar" title={`${user.name || ""} ${user.email}`.trim()}>{initials}</span>
            <button type="button" className="topbar-logout" onClick={logout}>Log out</button>
          </>
        )}
      </header>
      <div className="main">{children}</div>
    </div>
  );
}
