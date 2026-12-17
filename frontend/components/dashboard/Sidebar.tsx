"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { dueText, STATUS } from "@/lib/format";
import type { Project, User } from "@/lib/types";
import DashIcon from "./Icons";

export const FILTERS = [
  { id: "open", label: "Open" },
  { id: "all", label: "All" },
  { id: "closed", label: "Closed" },
  { id: "due", label: "Due soon" },
  { id: "won", label: "Won" },
  { id: "lost", label: "Lost" },
];

interface Props {
  user: User | null;
  projects: Project[] | null;
  counts: Record<string, number>;
  filter: string;
  onFilter: (id: string) => void;
  query: string;
  onQuery: (q: string) => void;
  processing: number;
  canCreate: boolean;
  onNew: () => void;
  open: boolean;
  onClose: () => void;
}

const FOLDED_KEY = "cl-sidebar-folded";

export default function Sidebar(props: Props) {
  const { user, projects, counts, filter, onFilter, query, onQuery, processing, canCreate, onNew, open, onClose } = props;
  const [folded, setFolded] = useState(false);
  const search = useRef<HTMLInputElement>(null);

  useEffect(() => {
    try { setFolded(localStorage.getItem(FOLDED_KEY) === "1"); } catch { /* private window */ }
  }, []);
  const fold = (next: boolean) => {
    setFolded(next);
    try { localStorage.setItem(FOLDED_KEY, next ? "1" : "0"); } catch { /* private window */ }
  };

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        fold(false);
        window.setTimeout(() => search.current?.focus(), 60);
      }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);

  const name = user?.name || user?.email?.split("@")[0] || "";

  async function logout() {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch {
      /* clear and redirect anyway */
    }
    window.location.href = "/login";
  }

  return (
    <>
      <div className={`dx-scrim ${open ? "on" : ""}`} onClick={onClose} aria-hidden="true" />
      <aside className={`dx-side-compact ${folded ? "folded" : ""} ${open ? "open" : ""}`} aria-label="Projects">
        <div className="dx-side-top">
          <img className="dx-compact-logo" src="/assistant-logo-cl.png" alt="Contractors List" />
          
          <nav className="dx-compact-nav">
            <button type="button" className="dx-nav-item" title="Home">
              <DashIcon name="home" size={20} />
            </button>
            <button type="button" className="dx-nav-item active" title="Projects">
              <DashIcon name="projects" size={20} />
            </button>
            <button type="button" className="dx-nav-item" title="Search" onClick={() => search.current?.focus()}>
              <DashIcon name="search" size={20} />
            </button>
          </nav>

          {canCreate && (
            <button type="button" className="dx-compact-add" onClick={() => { onNew(); onClose(); }} title="New project">
              <DashIcon name="plus" size={20} />
            </button>
          )}
        </div>

        <div className="dx-side-bottom">
          {user && (
            <button type="button" className="dx-compact-avatar" onClick={logout} title={`${name}\nClick to logout`}>
              {name.substring(0, 2).toUpperCase()}
            </button>
          )}
        </div>
      </aside>

      {/* Hidden search input for Ctrl+K */}
      <input ref={search} type="text" value={query} onChange={(e) => onQuery(e.target.value)} 
        placeholder="Search projects" aria-label="Search projects" style={{ position: 'absolute', left: '-9999px' }} />
      
      {/* Old sidebar kept hidden for filter logic */}
      <div style={{ display: 'none' }}>
        <div className="dx-chips" role="group" aria-label="Filter">
          {FILTERS.map((f) => (
            <button key={f.id} type="button" className={filter === f.id ? "on" : ""} aria-pressed={filter === f.id}
              onClick={() => onFilter(f.id)}>
              {f.label} <em>{counts[f.id] ?? 0}</em>
            </button>
          ))}
        </div>

        <nav className="dx-list" aria-label="Project list">
          {projects === null && <p className="dx-none">Loading projects…</p>}
          {projects?.map((p, i) => {
            const due = dueText(p.bid_due_date);
            const live = due && !["won", "lost", "submitted"].includes(p.status);
            return (
              <Link key={p.id} href={`/projects/${p.id}`} className="dx-row-p" title={p.name}
                style={{ animationDelay: `${Math.min(i, 14) * 30}ms` }}>
                <i><DashIcon name="projects" size={17} /></i>
                <span className="dx-label">
                  <b>{p.name}</b>
                  <small>
                    {p.sheet_count} {p.sheet_count === 1 ? "sheet" : "sheets"} · {STATUS[p.status]?.label || p.status}
                    {live && <em> · {due.text.toLowerCase()}</em>}
                  </small>
                </span>
              </Link>
            );
          })}
          {projects?.length === 0 && <p className="dx-none dx-label">No projects yet.</p>}
        </nav>

        <div className="dx-sync dx-label">
          <span className={`dx-live ${processing ? "busy" : ""}`} />
          {processing ? `${processing} PDF${processing === 1 ? "" : "s"} processing` : "All PDFs processed"}
        </div>

        <div className="dx-user">
          <span className="dx-avatar">{(name || "?").slice(0, 1).toUpperCase()}</span>
          <span className="dx-label dx-who"><b>{name}</b><small>{user?.email}</small></span>
          {user && (
            <button type="button" className="dx-out dx-label" onClick={logout} title="Log out" aria-label="Log out">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
                <polyline points="16 17 21 12 16 7" />
                <line x1="21" y1="12" x2="9" y2="12" />
              </svg>
            </button>
          )}
        </div>
      </div>
    </>
  );
}
