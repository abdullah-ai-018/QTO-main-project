"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { logout } from "@/lib/api";
import type { Project, User } from "@/lib/types";
import DashIcon from "./Icons";

export type View = "overview" | "all" | "open" | "due" | "won" | "lost";

interface Props {
  user: User | null;
  projects: Project[];
  view: View;
  counts: Record<View, number>;
  processing: number;
  canCreate: boolean;
  query: string;
  onQuery: (q: string) => void;
  onView: (view: View) => void;
  onNew: () => void;
  /** On a narrow screen the panel slides in over the page. */
  open: boolean;
  onClose: () => void;
}

const MAIN: { id: View; label: string; icon: string }[] = [
  { id: "overview", label: "Overview", icon: "overview" },
  { id: "all", label: "Projects", icon: "projects" },
];
const SAVED: { id: View; label: string; icon: string }[] = [
  { id: "open", label: "Open bids", icon: "open" },
  { id: "due", label: "Due soon", icon: "clock" },
  { id: "won", label: "Won", icon: "trophy" },
  { id: "lost", label: "Lost", icon: "lost" },
];
const DOTS = ["#fce011", "#7dd3fc", "#c4b5fd", "#6ee7b7"];
const FOLDED_KEY = "cl-sidebar-folded";

/**
 * The floating glass panel. It folds into a slim icon rail and opens again, a highlight glides to the view in use, and
 * the recent projects fold away. The helmet's glow sits behind the glass.
 */
export default function Sidebar(props: Props) {
  const { user, projects, view, counts, processing, canCreate, query, onQuery, onView, onNew, open, onClose } = props;
  const [folded, setFolded] = useState(false);
  const [tree, setTree] = useState(true);
  const [pill, setPill] = useState<{ top: number; height: number } | null>(null);
  const nav = useRef<HTMLElement>(null);
  const search = useRef<HTMLInputElement>(null);

  useEffect(() => {
    try { setFolded(localStorage.getItem(FOLDED_KEY) === "1"); } catch { /* private window */ }
  }, []);
  const fold = (next: boolean) => {
    setFolded(next);
    try { localStorage.setItem(FOLDED_KEY, next ? "1" : "0"); } catch { /* private window */ }
  };

  // The highlight is one element that moves to the chosen row, so it glides instead of jumping.
  useEffect(() => {
    const row = nav.current?.querySelector<HTMLElement>(`[data-view="${view}"]`);
    if (row) setPill({ top: row.offsetTop, height: row.offsetHeight });
  }, [view, folded, canCreate]);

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

  const item = (entry: { id: View; label: string; icon: string }) => (
    <button key={entry.id} type="button" data-view={entry.id} className={`dx-item ${view === entry.id ? "on" : ""}`}
      title={entry.label} onClick={() => { onView(entry.id); onClose(); }}>
      <DashIcon name={entry.icon} />
      <span className="dx-label">{entry.label}</span>
      {entry.id !== "overview" && <span className="dx-count">{counts[entry.id]}</span>}
    </button>
  );
  const name = user?.name || user?.email?.split("@")[0] || "";

  return (
    <>
      <div className={`dx-scrim ${open ? "on" : ""}`} onClick={onClose} aria-hidden="true" />
      <aside className={`dx-side dx-glass ${folded ? "folded" : ""} ${open ? "open" : ""}`} aria-label="Navigation">
        <div className="dx-brand">
          <img className="dx-mark" src="/assistant-logo-cl.png" alt="Contractors List" />
          <span className="dx-label dx-brandname">CONTRACTORS<b>LIST</b><small>AI-vetted construction O.S</small></span>
          <button type="button" className="dx-fold" onClick={() => fold(!folded)}
            aria-label={folded ? "Open the panel" : "Fold the panel"} aria-expanded={!folded}>
            <DashIcon name="chevron" size={14} />
          </button>
        </div>

        <label className="dx-search" title="Search projects (Ctrl K)">
          <DashIcon name="search" size={15} />
          <input ref={search} className="dx-label" value={query} placeholder="Search projects" aria-label="Search projects"
            onChange={(e) => onQuery(e.target.value)} />
          <kbd className="dx-label">Ctrl K</kbd>
        </label>

        <nav ref={nav} className="dx-nav">
          {pill && <span className="dx-pill" style={{ transform: `translateY(${pill.top}px)`, height: pill.height }} />}
          <p className="dx-group dx-label">Main</p>
          {MAIN.map(item)}
          {canCreate && (
            <button type="button" className="dx-item" title="New project" onClick={() => { onNew(); onClose(); }}>
              <DashIcon name="plus" />
              <span className="dx-label">New project</span>
            </button>
          )}
          <p className="dx-group dx-label">Saved views</p>
          {SAVED.map(item)}

          <button type="button" className="dx-group dx-label dx-treehead" onClick={() => setTree((t) => !t)} aria-expanded={tree}>
            Recent projects <span className={`dx-caret ${tree ? "on" : ""}`}><DashIcon name="down" size={13} /></span>
          </button>
          <div className={`dx-tree ${tree ? "on" : ""}`}>
            <div>
              {projects.slice(0, 4).map((p, i) => (
                <Link key={p.id} href={`/projects/${p.id}`} className="dx-leaf" title={p.name} tabIndex={tree ? 0 : -1}>
                  <i style={{ background: DOTS[i % DOTS.length] }} />
                  <span className="dx-label">{p.name}</span>
                </Link>
              ))}
            </div>
          </div>
        </nav>

        <div className="dx-sync dx-label">
          <span className={`dx-live ${processing ? "busy" : ""}`} />
          {processing ? `${processing} PDF${processing === 1 ? "" : "s"} processing` : "All PDFs processed"}
        </div>

        <div className="dx-user">
          <span className="dx-avatar">{(name || "?").slice(0, 1).toUpperCase()}</span>
          <span className="dx-label dx-who"><b>{name}</b><small>{user?.email}</small></span>
          <button type="button" className="dx-out" onClick={logout} title="Log out" aria-label="Log out">
            <DashIcon name="logout" size={16} />
          </button>
        </div>
      </aside>
    </>
  );
}
