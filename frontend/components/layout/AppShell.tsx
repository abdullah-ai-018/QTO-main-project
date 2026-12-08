"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import ThemeToggle from "@/components/layout/ThemeToggle";
import { api } from "@/lib/api";
import type { User } from "@/lib/types";
import "./shell-night.css";

/** Brand mark: the Protake sign, white (it sits on the blue rail). */
export function Logo({ size = 26 }: { size?: number; light?: boolean }) {
  return <img src="/protake-mark.png" alt="Protake" height={size} style={{ display: "block", height: size, width: "auto" }} />;
}

/** App frame: dark left rail with navigation and account, page content on the right. */
export default function AppShell({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  useEffect(() => {
    api<User>("/auth/me").then(setUser).catch(() => {});
  }, []);
  const initials = (user?.name || user?.email || "?").split(/[\s@.]/).filter(Boolean).slice(0, 2).map((s) => s[0]).join("").toUpperCase();
  return (
    <div className="shell night">
      <header className="topbar">
        <Link href="/projects" className="topbar-brand" title="Projects" aria-label="Contractors List, all projects">
          <img className="brand-mark" src="/assistant-logo-cl.png" alt="" />
          <span className="brand-name">CONTRACTORS<b>LIST</b><small>AI-vetted construction O.S</small></span>
        </Link>
        <span className="spacer" />
        <ThemeToggle />
        {user && <span className="avatar" title={`${user.name || ""} ${user.email}`.trim()}>{initials}</span>}
      </header>
      <div className="main">{children}</div>
    </div>
  );
}
