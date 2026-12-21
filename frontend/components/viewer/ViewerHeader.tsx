"use client";

import { useEffect, useRef, useState } from "react";
import Brand from "@/components/layout/Brand";
import TestSignOut from "@/components/layout/TestSignOut";
import TradeSwitcher from "@/components/layout/TradeSwitcher";
import Icon from "@/components/layout/Icon";
import { useProcessing } from "@/components/project/ProcessingPopup";
import { api } from "@/lib/api";
import type { User } from "@/lib/types";
import { MenuBar, type RibbonTab } from "./TopRibbon";

/** Two letters for the account circle: the first letters of the name, else of the e-mail. */
function initials(user: User | null): string {
  if (!user) return "";
  const words = (user.name || "").trim().split(/\s+/).filter(Boolean);
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return user.email.slice(0, 2).toUpperCase();
}

/**
 * The plan viewer's header: the brand, the menu row (Project, Plans, Assemblies and the plain items), the plan search
 * (Ctrl+K or Cmd+K), the processing bell, help and the account.
 */
export default function ViewerHeader({ projectId, tabs, onSearch, onHelp }: {
  projectId: string;
  tabs: RibbonTab[];
  onSearch: (text: string) => void;
  onHelp: () => void;
}) {
  const [query, setQuery] = useState("");
  const [user, setUser] = useState<User | null>(null);
  const [mac, setMac] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const processing = useProcessing();

  useEffect(() => {
    let live = true;
    api<User>("/auth/me").then((me) => { if (live) setUser(me); }).catch(() => undefined);
    setMac(/mac|iphone|ipad/i.test(navigator.platform || navigator.userAgent));
    return () => { live = false; };
  }, []);

  // Ctrl+K (Cmd+K on a Mac) puts the cursor in the search, before the plan's own keys see it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        e.stopImmediatePropagation();
        input.current?.focus();
        input.current?.select();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);

  const running = !!processing?.steps.some((s) => s.state === "running");
  const warnings = processing?.warnings.length ?? 0;
  const bellTitle = running ? `Processing: ${processing?.now}` : warnings
    ? `${warnings} processing ${warnings === 1 ? "warning" : "warnings"}` : "Processing is done. Nothing new.";

  return (
    <header className="viewer-toolbar vh" aria-label="Plan viewer">
      <Brand href={`/projects/${projectId}`} title="Back to the project" />

      <TradeSwitcher projectId={projectId} />

      <MenuBar tabs={tabs} />

      <div className="vh-right">
        <form className="vh-search" role="search" onSubmit={(e) => { e.preventDefault(); onSearch(query); }}>
          <Icon name="search" size={15} />
          <input ref={input} type="search" aria-label="Search plans, elements, or takeoff" placeholder="Search plans, elements, or takeoff..."
            value={query} onChange={(e) => setQuery(e.target.value)} />
          <kbd aria-hidden="true">{mac ? "⌘K" : "Ctrl K"}</kbd>
        </form>
        <button type="button" className="vh-icon" title={bellTitle} aria-label={bellTitle}
          onClick={() => processing?.requestOpen()}>
          <Icon name="bell" size={18} />
          {(running || warnings > 0) && <i className={`vh-dot ${running ? "busy" : ""}`} aria-hidden="true" />}
        </button>
        <button type="button" className="vh-icon" title="Help: every tool and its key" aria-label="Help" onClick={onHelp}>
          <Icon name="help" size={18} />
        </button>
        <span className="vh-avatar" title={user ? `${user.name || user.email} · ${user.email}` : "Account"}
          aria-label={user ? `Account: ${user.name || user.email}` : "Account"}>
          {initials(user)}
        </span>
        <TestSignOut />
      </div>
    </header>
  );
}
