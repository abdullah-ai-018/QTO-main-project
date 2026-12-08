"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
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
  /** The projects of the chosen filter and search, in order. null while they load. */
  projects: Project[] | null;
  counts: Record<string, number>;
  filter: string;
  onFilter: (id: string) => void;
  query: string;
  onQuery: (q: string) => void;
  processing: number;
  canCreate: boolean;
  onNew: () => void;
  /** On a narrow screen the panel slides in over the page. */
  open: boolean;
  onClose: () => void;
}

const FOLDED_KEY = "cl-sidebar-folded";

/**
 * The floating glass panel: the one place the projects are listed. Search and filters sit above the list; it folds into
 * a slim rail of folders and opens again.
 */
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

  return (
    <>
      <div className={`dx-scrim ${open ? "on" : ""}`} onClick={onClose} aria-hidden="true" />
      <aside className={`dx-side dx-glass ${folded ? "folded" : ""} ${open ? "open" : ""}`} aria-label="Projects">
        <div className="dx-brand">
          <img className="dx-mark" src="/assistant-logo-cl.png" alt="Contractors List" />
          <span className="dx-label dx-brandname">CONTRACTORS<b>LIST</b><small>AI-vetted construction O.S</small></span>
          <button type="button" className="dx-fold" onClick={() => fold(!folded)}
            aria-label={folded ? "Open the panel" : "Fold the panel"} aria-expanded={!folded}>
            <DashIcon name="chevron" size={14} />
          </button>
        </div>

        <label className="dx-search" title="Search projects (Ctrl K)" onClick={() => folded && fold(false)}>
          <DashIcon name="search" size={15} />
          <input ref={search} className="dx-label" value={query} placeholder="Search name, client, address"
            aria-label="Search projects" onChange={(e) => onQuery(e.target.value)} />
          <kbd className="dx-label">Ctrl K</kbd>
        </label>

        {canCreate && (
          <button type="button" className="dx-new" onClick={() => { onNew(); onClose(); }} title="New project">
            <DashIcon name="plus" size={16} /><span className="dx-label">New project</span>
          </button>
        )}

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
          {projects?.length === 0 && <p className="dx-none dx-label">No projects match.</p>}
        </nav>

        <div className="dx-sync dx-label">
          <span className={`dx-live ${processing ? "busy" : ""}`} />
          {processing ? `${processing} PDF${processing === 1 ? "" : "s"} processing` : "All PDFs processed"}
        </div>

        <div className="dx-user">
          <span className="dx-avatar">{(name || "?").slice(0, 1).toUpperCase()}</span>
          <span className="dx-label dx-who"><b>{name}</b><small>{user?.email}</small></span>
        </div>
      </aside>
    </>
  );
}
