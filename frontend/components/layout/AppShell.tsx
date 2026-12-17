"use client";

import { useEffect, useState } from "react";
import Brand from "@/components/layout/Brand";
import TestSignOut from "@/components/layout/TestSignOut";
import ThemeToggle from "@/components/layout/ThemeToggle";
import { api } from "@/lib/api";
import type { User } from "@/lib/types";
import "./shell-light.css";

/** App frame: dark left rail with navigation and account, page content on the right. */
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
        <Brand href="/home" />
        <span className="spacer" />
        <ThemeToggle />
        {user && <span className="avatar" title={`${user.name || ""} ${user.email}`.trim()}>{initials}</span>}
        <TestSignOut />
      </header>
      <div className="main">{children}</div>
    </div>
  );
}
