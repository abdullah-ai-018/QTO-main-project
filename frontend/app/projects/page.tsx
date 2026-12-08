"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import type { DashboardData } from "@/components/dashboard/data";
import DashIcon from "@/components/dashboard/Icons";
import NewProject from "@/components/dashboard/NewProject";
import Sidebar from "@/components/dashboard/Sidebar";
import SiteScene from "@/components/dashboard/SiteScene";
import { PdfCard } from "@/components/dashboard/UploadPill";
import { api, useRequireAuth } from "@/lib/api";
import type { Project, User } from "@/lib/types";
import "@/components/dashboard/dashboard.css";
import "@/components/dashboard/upload.css";
import "@/components/dashboard/night.css";

const REFRESH_MS = 15000; // while a PDF is processing

const isOpen = (p: Project) => !["won", "lost"].includes(p.status);

function dueSoon(p: Project): boolean {
  if (!p.bid_due_date || ["won", "lost", "submitted"].includes(p.status)) return false;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  return (new Date(`${p.bid_due_date}T00:00:00`).getTime() - today.getTime()) / 86400000 <= 7;
}

function matches(p: Project, filter: string): boolean {
  if (filter === "all") return true;
  if (filter === "open") return isOpen(p);
  if (filter === "closed") return !isOpen(p);
  if (filter === "due") return dueSoon(p);
  return p.status === filter;
}

export default function ProjectsPage() {
  const ready = useRequireAuth();
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [stats, setStats] = useState<DashboardData | null>(null);
  const [error, setError] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [dropped, setDropped] = useState<File[]>([]);
  const [over, setOver] = useState(false);
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState("open");
  const [drawer, setDrawer] = useState(false);
  // The viewer's menu (New project) opens this page with the new-project form already open.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("new") === "1") setShowForm(true);
  }, []);

  const loadProjects = useCallback(() => api<Project[]>("/projects").then((all) => { setProjects(all); return all; }), []);
  const loadStats = useCallback(() => api<DashboardData>("/dashboard").then(setStats).catch((e) => setError(e.message)), []);

  useEffect(() => {
    if (!ready) return;
    Promise.all([api<User>("/auth/me"), loadProjects()]).then(([me, all]) => {
      setUser(me);
      // An empty workspace opens on the form: the first thing to do is add a project.
      if (all.length === 0 && me.role !== "member") setShowForm(true);
      // A person added to one project lands straight in it.
      if (all.length === 1 && me.role === "member") router.replace(`/projects/${all[0].id}`);
    }).catch((e) => setError(e.message));
    void loadStats();
  }, [ready, router, loadProjects, loadStats]);

  const processing = stats ? stats.projects.reduce((n, p) => n + p.processing, 0) : 0;
  useEffect(() => {
    if (!processing) return;
    const timer = window.setInterval(() => void loadStats(), REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [processing, loadStats]);

  const all = useMemo(() => projects || [], [projects]);
  const shown = useMemo(() => {
    if (projects === null) return null;
    const needle = q.trim().toLowerCase();
    return all
      .filter((p) => (needle ? true : matches(p, filter))) // a search looks through every project
      .filter((p) => !needle || `${p.name} ${p.client} ${p.address}`.toLowerCase().includes(needle))
      .sort((a, b) => (a.bid_due_date || "9999").localeCompare(b.bid_due_date || "9999"));
  }, [projects, all, q, filter]);

  const counts: Record<string, number> = {
    all: all.length,
    open: all.filter(isOpen).length,
    closed: all.filter((p) => !isOpen(p)).length,
    due: all.filter(dueSoon).length,
    won: all.filter((p) => p.status === "won").length,
    lost: all.filter((p) => p.status === "lost").length,
  };
  const canCreate = !!user && user.role !== "member";
  const openForm = (files: File[] = []) => { setDropped(files); setShowForm(true); };

  return (
    <div className="dx">
      <div className="dx-bg" aria-hidden="true">
        <SiteScene />
      </div>

      <Sidebar user={user} projects={shown} counts={counts} filter={filter} onFilter={(id) => { setFilter(id); setQ(""); }}
        query={q} onQuery={setQ} processing={processing} canCreate={canCreate} onNew={() => openForm()}
        open={drawer} onClose={() => setDrawer(false)} />

      <main className="dx-main">
        <button type="button" className="dx-menu" onClick={() => setDrawer(true)} aria-label="Open projects">
          <DashIcon name="menu" size={20} />
        </button>

        {error && <div className="dx-error" role="alert">{error}</div>}

        {canCreate ? (
          <button type="button" className={`dx-add dx-glass ${over ? "over" : ""}`} onClick={() => openForm()}
            onDragOver={(e) => { e.preventDefault(); setOver(true); }}
            onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOver(false); }}
            onDrop={(e) => { e.preventDefault(); setOver(false); openForm(Array.from(e.dataTransfer.files)); }}>
            <span className="dx-add-art" aria-hidden="true">
              <PdfCard /><PdfCard /><PdfCard />
              <span className="dx-add-plus"><DashIcon name="plus" size={30} /></span>
            </span>
            <span className="dx-add-title">{over ? "Release to start the project" : "Add project"}</span>
            <span className="dx-add-sub">Click to begin, or drop a plan PDF here</span>
            <span className="dx-vector">Vector PDFs only</span>
          </button>
        ) : user && (
          <div className="dx-add dx-glass"><span className="dx-add-sub">Choose a project from the panel to open it.</span></div>
        )}
      </main>

      {showForm && (
        <NewProject initialFiles={dropped}
          onClose={(created) => { setShowForm(false); setDropped([]); if (created) { void loadProjects(); void loadStats(); } }}
          onOpen={(p, uploaded) => router.push(`/projects/${p.id}${uploaded ? "?uploaded=1" : ""}`)} />
      )}
    </div>
  );
}
