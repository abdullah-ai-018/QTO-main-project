"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import { api, logout } from "@/lib/api";
import type { User } from "@/lib/types";

/** Brand mark: a board sheet with a measured edge. */
export function Logo({ size = 26, light = true }: { size?: number; light?: boolean }) {
  const ink = light ? "#ffffff" : "#17222c";
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" fill="none" aria-label="Drywall Takeoff">
      <rect x="5" y="7" width="22" height="18" rx="1.5" stroke={ink} strokeWidth="2" />
      <path d="M5 29h22M5 27.5v3M27 27.5v3" stroke="#f2c230" strokeWidth="2" strokeLinecap="round" />
      <path d="M11 7v18M21 7v18" stroke={ink} strokeWidth="1.25" opacity=".45" />
    </svg>
  );
}

/** App frame: dark left rail with navigation and account, page content on the right. */
export default function AppShell({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const path = usePathname();
  useEffect(() => {
    api<User>("/auth/me").then(setUser).catch(() => {});
  }, []);
  const initials = (user?.name || user?.email || "?").split(/[\s@.]/).filter(Boolean).slice(0, 2).map((s) => s[0]).join("").toUpperCase();
  return (
    <div className="shell">
      <nav className="rail" aria-label="Main">
        <Link href="/projects" className="mark-logo" title="Projects"><Logo /></Link>
        <Link href="/projects" className={path?.startsWith("/projects") ? "on" : ""} title="Projects" aria-label="Projects">
          <Icon name="folder" size={20} />
        </Link>
        <span className="spacer" />
        {user && <span className="avatar" title={`${user.name || ""} ${user.email}`.trim()}>{initials}</span>}
        <button
          title="Log out"
          aria-label="Log out"
          onClick={logout}
        >
          <Icon name="logout" size={19} />
        </button>
      </nav>
      <div className="main">{children}</div>
    </div>
  );
}
