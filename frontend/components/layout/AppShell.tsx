"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import ThemeToggle from "@/components/layout/ThemeToggle";
import { api, logout } from "@/lib/api";
import type { User } from "@/lib/types";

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
    <div className="shell">
      <header className="topbar">
        <Link href="/projects" className="topbar-brand" title="Projects" aria-label="Protake, all projects">
          <img src="/protake-mark.png" alt="" height={22} />
          <img src="/protake-word.png" alt="Protake" height={7} />
        </Link>
        <span className="spacer" />
        <ThemeToggle />
        {user && <span className="avatar" title={`${user.name || ""} ${user.email}`.trim()}>{initials}</span>}
        <button title="Log out" aria-label="Log out" onClick={logout}>
          <Icon name="logout" size={17} />
        </button>
      </header>
      <div className="main">{children}</div>
    </div>
  );
}
