"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ActivityChart, CountUp, Pipeline, ScaleGauge } from "@/components/dashboard/Charts";
import type { DashboardData } from "@/components/dashboard/data";
import DashIcon from "@/components/dashboard/Icons";
import NewProject from "@/components/dashboard/NewProject";
import { AssistantCard, AttentionTable } from "@/components/dashboard/Panels";
import Sidebar, { type View } from "@/components/dashboard/Sidebar";
import { api, useRequireAuth } from "@/lib/api";
import { dueText, STATUS } from "@/lib/format";
import type { Project, User } from "@/lib/types";
import "@/components/dashboard/dashboard.css";

const FILTERS = [
  { id: "open", label: "Open" },
  { id: "all", label: "All" },
  { id: "closed", label: "Closed" },
];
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
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState("open");
  const [view, setView] = useState<View>("overview");
  const [drawer, setDrawer] = useState(false);
  const list = useRef<HTMLElement>(null);
  // The clock is the browser's: reading it only after the page is mounted keeps the server's first paint the same.
  const [now, setNow] = useState<Date | null>(null);
  useEffect(() => setNow(new Date()), []);

  // The viewer's menu (New project) opens this page with the new-project form already open.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("new") === "1") setShowForm(true);
  }, []);

  useEffect(() => {
    if (!ready) return;
    Promise.all([api<User>("/auth/me"), api<Project[]>("/projects")]).then(([me, all]) => {
      setUser(me);
      setProjects(all);
      // An empty workspace opens on the form: the first thing to do is add a project.
      if (all.length === 0 && me.role !== "member") setShowForm(true);
      // A person added to one project lands straight in it.
      if (all.length === 1 && me.role === "member") router.replace(`/projects/${all[0].id}`);
    }).catch((e) => setError(e.message));
  }, [ready, router]);

  const loadStats = useCallback(() => api<DashboardData>("/dashboard").then(setStats).catch((e) => setError(e.message)), []);
  useEffect(() => { if (ready) void loadStats(); }, [ready, loadStats]);
  const processing = stats ? stats.projects.reduce((n, p) => n + p.processing, 0) : 0;
  useEffect(() => {
    if (!processing) return;
    const timer = window.setInterval(() => void loadStats(), REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [processing, loadStats]);

  const toList = () => window.setTimeout(() => list.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 30);

  function choose(next: View) {
    setView(next);
    if (next === "overview") {
      window.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }
    setFilter(next);
    toList();
  }

  const all = useMemo(() => projects || [], [projects]);
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return all
      .filter((p) => matches(p, filter))
      .filter((p) => !needle || `${p.name} ${p.client} ${p.address}`.toLowerCase().includes(needle))
      .sort((a, b) => (a.bid_due_date || "9999").localeCompare(b.bid_due_date || "9999"));
  }, [all, q, filter]);

  const counts: Record<View, number> = {
    overview: 0,
    all: all.length,
    open: all.filter(isOpen).length,
    due: all.filter(dueSoon).length,
    won: all.filter((p) => p.status === "won").length,
    lost: all.filter((p) => p.status === "lost").length,
  };
  const canCreate = !!user && user.role !== "member";
  const hour = now?.getHours();
  const greeting = hour === undefined ? "Hello" : hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  const name = user?.name || user?.email?.split("@")[0] || "";
  const attention = stats?.attention || [];
  const totals = stats?.totals;

  const kpis = [
    { label: "Projects", icon: "projects", value: totals?.projects, note: stats && `+${stats.week.projects} this week` },
    { label: "Plan sheets", icon: "sheet", value: totals?.sheets, note: stats && `+${stats.week.sheets.toLocaleString()} this week` },
    { label: "Floor plans", icon: "overview", value: totals?.floor_plans, note: totals && `${totals.verified} scale verified` },
    { label: "Wall tags found", icon: "open", value: totals?.marks, note: stats && `+${stats.week.marks.toLocaleString()} this week` },
    { label: "Walls traced", icon: "arrow", value: totals?.walls, note: totals && `${totals.length_ft.toLocaleString()} LF` },
  ];

  return (
    <div className="dx">
      <div className="dx-bg" aria-hidden="true">
        <span className="dx-blob a" /><span className="dx-blob b" /><span className="dx-blob c" />
        <img src="/assistant-logo-cl.png" alt="" />
      </div>

      <Sidebar user={user} projects={all} view={view} counts={counts} processing={processing} canCreate={canCreate}
        query={q} onQuery={(value) => { setQ(value); if (value) { setFilter("all"); setView("all"); toList(); } }}
        onView={choose} onNew={() => setShowForm(true)} open={drawer} onClose={() => setDrawer(false)} />

      <main className="dx-main">
        <header className="dx-head">
          <button type="button" className="dx-menu" onClick={() => setDrawer(true)} aria-label="Open navigation"><DashIcon name="menu" size={20} /></button>
          <div>
            <h1>Overview</h1>
            <p>
              {greeting}{name && `, ${name}`}. {stats
                ? attention.length ? <><em>{attention.length} project{attention.length === 1 ? "" : "s"}</em> need attention.</> : "Everything is in order."
                : "Reading your projects…"}
            </p>
          </div>
          <span className="dx-date">{now?.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}</span>
          {canCreate && <button type="button" className="dx-btn" onClick={() => setShowForm(true)}><DashIcon name="plus" size={15} /> New project</button>}
        </header>

        {error && <div className="dx-error" role="alert">{error}</div>}

        <section className="dx-kpis" aria-label="Totals">
          {kpis.map((k, i) => (
            <div key={k.label} className="dx-kpi" style={{ animationDelay: `${i * 70}ms` }}>
              <small><DashIcon name={k.icon} size={13} />{k.label}</small>
              <b><CountUp value={k.value} /></b>
              <em>{k.note || " "}</em>
            </div>
          ))}
        </section>

        <div className="dx-row two">
          <ActivityChart days={stats?.activity || []} />
          <ScaleGauge verified={totals?.verified || 0} plans={totals?.floor_plans || 0} dueSoon={counts.due} />
        </div>

        <div className="dx-row three">
          <Pipeline projects={all} onPick={(status) => { setFilter(status); setView("all"); toList(); }} />
          <AttentionTable items={attention} projects={all} rows={stats?.projects || []} />
          <AssistantCard items={attention} loading={!stats} />
        </div>

        <section ref={list} className="dx-projects" aria-label="Projects">
          <div className="dx-listhead">
            <h2>{filter === "due" ? "Bids due soon" : STATUS[filter]?.label || "Projects"} <em>{shown.length}</em></h2>
            <label className="dx-find">
              <DashIcon name="search" size={15} />
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name, client, address" aria-label="Search projects" />
            </label>
            <div className="dx-seg wide" role="group" aria-label="Filter">
              {FILTERS.map((f) => (
                <button key={f.id} type="button" className={filter === f.id ? "on" : ""} onClick={() => setFilter(f.id)}>{f.label}</button>
              ))}
            </div>
          </div>

          {projects === null ? <p className="dx-empty">Loading projects…</p> : (
            <div className="dx-grid">
              {canCreate && (
                <button type="button" className="dx-proj add" onClick={() => setShowForm(true)}>
                  <span><DashIcon name="plus" size={22} /></span>
                  <h3>Add a project</h3>
                  <p>Create a project and upload its plan set.</p>
                </button>
              )}
              {shown.map((p, index) => {
                const due = dueText(p.bid_due_date);
                const live = due && !["won", "lost", "submitted"].includes(p.status);
                const row = stats?.projects.find((r) => r.id === p.id);
                return (
                  <Link key={p.id} href={`/projects/${p.id}`} className="dx-proj dx-glass" style={{ animationDelay: `${Math.min(index, 12) * 45}ms` }}>
                    <div className="top">
                      <span className="icon"><DashIcon name="projects" size={16} /></span>
                      <span className={`badge ${p.status}`}>{STATUS[p.status]?.label || p.status}</span>
                    </div>
                    <h3>{p.name}</h3>
                    <p>{[p.client, p.address].filter(Boolean).join(" · ") || "No client or address yet"}</p>
                    <div className="facts">
                      <span><b>{p.sheet_count}</b> sheets</span>
                      <span><b>{row?.floor_plans ?? "–"}</b> plans</span>
                      <span><b>{row?.marks ?? "–"}</b> tags</span>
                    </div>
                    <div className="foot">
                      {p.bid_due_date
                        ? <span className={live ? `due ${due.cls}` : ""}>Bid {new Date(`${p.bid_due_date}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" })}{live ? ` · ${due.text.toLowerCase()}` : ""}</span>
                        : <span>No bid date</span>}
                      <span className="go">Open <DashIcon name="arrow" size={13} /></span>
                    </div>
                  </Link>
                );
              })}
            </div>
          )}
          {projects !== null && shown.length === 0 && <p className="dx-empty">No projects match. Try another search or filter.</p>}
        </section>
      </main>

      {showForm && <NewProject onClose={() => setShowForm(false)} onCreated={(p) => router.push(`/projects/${p.id}`)} />}
    </div>
  );
}
