"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { PlanFile, Project, User } from "@/lib/types";
import Brand from "@/components/layout/Brand";
import TestSignOut from "@/components/layout/TestSignOut";
import DashIcon from "./Icons";
import NewProject from "./NewProject";
import "./dashboard.css";
import "./upload.css";
import "./night.css";
import "./home.css";

export type HomeSection = "home" | "projects" | "takeoffs" | "quantities";

export interface HomeApi {
  user: User | null;
  canCreate: boolean;
  /** Opens the new-project form, optionally with PDFs already chosen. */
  openForm: (files?: File[]) => void;
}

/** The picture shown whenever a list has nothing in it. */
export function EmptyState({ title, text, onNew, hint }: { title: string; text: string; onNew?: () => void; hint?: string }) {
  return (
    <div className="ph-empty">
      <svg width="96" height="96" viewBox="0 0 96 96" fill="none" stroke="#fce011" strokeWidth="2.4" strokeLinejoin="round" aria-hidden="true">
        <path d="M48 14l34 16-34 16-34-16z" /><path d="M14 46l34 16 34-16" opacity=".7" /><path d="M14 62l34 16 34-16" opacity=".45" />
      </svg>
      <h2>{title}</h2>
      <p>{text}</p>
      {onNew && <button type="button" className="ph-btn" onClick={onNew}><DashIcon name="plus" size={16} />New Project</button>}
      {onNew && hint && <span className="ph-hint">{hint}</span>}
    </div>
  );
}

const NAV: { id: HomeSection; label: string; href: string; icon: string }[] = [
  { id: "home", label: "Home", href: "/home", icon: "home" },
  { id: "projects", label: "Projects", href: "/projects", icon: "projects" },
  { id: "takeoffs", label: "Takeoffs", href: "/takeoffs", icon: "ruler" },
  { id: "quantities", label: "Quantities", href: "/quantities", icon: "calc" },
];

/**
 * The frame of the home screens: the left menu, the header bar (title, search, New Project, bell, avatar) and the new-project
 * form. Every home screen renders its own body inside it.
 */
export default function HomeShell({ active, title, processing = 0, query, onQuery, onCreated, children }: {
  active: HomeSection; title: string; processing?: number; query?: string; onQuery?: (q: string) => void;
  /** A project was just created, so the screen should load its list again. */
  onCreated?: () => void;
  children: (home: HomeApi) => React.ReactNode;
}) {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [dropped, setDropped] = useState<File[]>([]);
  const [resumeProject, setResumeProject] = useState<Project | null>(null);
  const [resumeFilenames, setResumeFilenames] = useState<string[]>([]);
  const [over, setOver] = useState(false);
  useEffect(() => { api<User>("/auth/me").then(setUser).catch(() => undefined); }, []);
  // The viewer's menu (New project) opens the projects screen with the form already open; `?processing=<id>` resumes Step 2 after refresh.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("new") === "1") setShowForm(true);
    const procId = params.get("processing");
    if (procId) {
      Promise.all([api<Project>(`/projects/${procId}`), api<PlanFile[]>(`/projects/${procId}/files`)])
        .then(([proj, files]) => {
          setResumeProject(proj);
          setResumeFilenames(files.map((f) => f.filename));
          setShowForm(true);
        })
        .catch(() => undefined);
    }
  }, []);

  const canCreate = !!user;
  const openForm = (files: File[] = []) => { setResumeProject(null); setResumeFilenames([]); setDropped(files); setShowForm(true); };
  const name = user?.name || user?.email?.split("@")[0] || "?";
  const status = processing ? `${processing} PDF${processing === 1 ? "" : "s"} processing` : "All PDFs processed";

  return (
    <div className="dx ph">
      <aside className="ph-nav" aria-label="Menu">
        <Brand href="/home" />
        {NAV.map((n) => (
          <Link key={n.id} href={n.href} className={`ph-item ${active === n.id ? "on" : ""}`} aria-current={active === n.id ? "page" : undefined}>
            <DashIcon name={n.icon} size={18} />{n.label}
          </Link>
        ))}
        <span className="ph-gap" />
        <div className="ph-ai">
          <b>AI Takeoff</b>
          <p>Upload drawings and get quantities automatically.</p>
          <div className="ph-sync"><i className={processing ? "busy" : ""} />{status}</div>
        </div>
      </aside>

      <div className="ph-main">
        <header className="ph-top">
          <h1>{title}</h1>
          {onQuery && (
            <label className="ph-search">
              <DashIcon name="search" size={15} />
              <input value={query || ""} placeholder={`Search ${title.toLowerCase()}…`} aria-label={`Search ${title}`} onChange={(e) => onQuery(e.target.value)} />
              {query && (
                <button type="button" className="ph-search-clear" aria-label={`Clear ${title} search`} onClick={() => onQuery("")}>
                  ×
                </button>
              )}
            </label>
          )}
          <span className="ph-gap2" />
          {canCreate && <button type="button" className="ph-btn ph-btn-top" onClick={() => openForm()}><DashIcon name="plus" size={16} />New Project</button>}
          <span className="ph-bell" title={status}>
            <DashIcon name="bell" size={17} />
            {processing > 0 && <em>{processing}</em>}
          </span>
          <span className="ph-avatar" title={user?.email || ""}>{name.slice(0, 1).toUpperCase()}</span>
          <TestSignOut />
        </header>

        <div className={`ph-body ${over ? "over" : ""}`}
          onDragOver={(e) => { if (canCreate && e.dataTransfer.types.includes("Files")) { e.preventDefault(); setOver(true); } }}
          onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOver(false); }}
          onDrop={(e) => { if (!canCreate) return; e.preventDefault(); setOver(false); openForm(Array.from(e.dataTransfer.files)); }}>
          {children({ user, canCreate, openForm })}
        </div>
      </div>

      {showForm && (
        <NewProject
          initialFiles={dropped}
          resumeProject={resumeProject}
          resumeFilenames={resumeFilenames}
          onClose={(created) => { setShowForm(false); setDropped([]); setResumeProject(null); setResumeFilenames([]); if (created) onCreated?.(); }}
          onOpen={(p, uploaded) => router.push(`/projects/${p.id}${uploaded ? "?uploaded=1" : ""}`)} />
      )}
    </div>
  );
}
