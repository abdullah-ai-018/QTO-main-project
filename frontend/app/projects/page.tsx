"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import Icon from "@/components/layout/Icon";
import AppShell from "@/components/layout/AppShell";
import { api, useRequireAuth } from "@/lib/api";
import { dueText, STATUS } from "@/lib/format";
import type { Project, User } from "@/lib/types";

const FILTERS = [
  { id: "open", label: "Open" },
  { id: "all", label: "All" },
  { id: "closed", label: "Closed" },
] as const;

export default function ProjectsPage() {
  const ready = useRequireAuth();
  const router = useRouter();
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [form, setForm] = useState({ name: "", client: "", address: "", bid_due_date: "" });
  const [error, setError] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [team, setTeam] = useState<{ email: string; password: string }[]>([]);
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["id"]>("open");

  useEffect(() => {
    if (!ready) return;
    Promise.all([api<User>("/auth/me"), api<Project[]>("/projects")]).then(([me, list]) => {
      setProjects(list);
      // A person added to one project lands straight in it.
      if (list.length === 1 && me.role === "member") router.replace(`/projects/${list[0].id}`);
    }).catch((e) => setError(e.message));
  }, [ready, router]);

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const members = team.filter((m) => m.email.trim() || m.password);
      const p = await api<Project>("/projects", { body: { ...form, bid_due_date: form.bid_due_date || null, members } });
      router.push(`/projects/${p.id}`);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm({ ...form, [k]: e.target.value });

  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (projects || [])
      .filter((p) => filter === "all" || (filter === "open" ? !["won", "lost"].includes(p.status) : ["won", "lost"].includes(p.status)))
      .filter((p) => !needle || `${p.name} ${p.client} ${p.address}`.toLowerCase().includes(needle))
      .sort((a, b) => (a.bid_due_date || "9999").localeCompare(b.bid_due_date || "9999"));
  }, [projects, q, filter]);

  return (
    <AppShell>
      <main className="page">
        <section className="hero" aria-label="Overview">
          <div>
            <h1>Projects</h1>
            <p className="muted" style={{ margin: "4px 0 0" }}>Upload a plan set, trace the walls, and get the board count.</p>
          </div>
          <div className="stats">
            <div className="stat"><b>{projects?.length ?? "–"}</b><span>projects</span></div>
            <div className="stat"><b>{projects ? projects.filter((p) => !["won", "lost"].includes(p.status)).length : "–"}</b><span>open bids</span></div>
            <div className="stat"><b>{projects ? projects.reduce((t, p) => t + p.sheet_count, 0) : "–"}</b><span>sheets</span></div>
          </div>
        </section>
        <div className="page-head">
          <div>
            <h2 style={{ margin: 0 }}>Your projects</h2>
            <div className="sub">{projects ? `${projects.length} project${projects.length === 1 ? "" : "s"}, soonest bid first` : " "}</div>
          </div>
          <span className="spacer" />
          <button className="primary" onClick={() => setShowForm((s) => !s)} aria-expanded={showForm}>
            <Icon name="plus" size={16} /> New project
          </button>
        </div>

        {showForm && (
          <form className="panel" onSubmit={create} style={{ marginBottom: 20 }}>
            <div className="panel-head"><h2 style={{ margin: 0 }}>New project</h2></div>
            <div className="panel-body">
              <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))" }}>
                <label className="field">Project name<input required autoFocus value={form.name} onChange={set("name")} placeholder="e.g. 120 Main St, 3rd floor fit-out" /></label>
                <label className="field">Client / GC<input value={form.client} onChange={set("client")} /></label>
                <label className="field">Site address<input value={form.address} onChange={set("address")} /></label>
                <label className="field">Bid due<input type="date" value={form.bid_due_date} onChange={set("bid_due_date")} /></label>
              </div>
              <div style={{ marginTop: 16 }}>
                <strong>People on this project</strong>
                <p className="xs muted" style={{ margin: "2px 0 0" }}>
                  Optional, up to 3. Choose an email and a password for each person and share them. They log in with these and see only this project.
                </p>
                <div className="team-rows">
                  {team.map((m, i) => (
                    <div key={i} className="team-row">
                      <label className="field">Email<input type="email" value={m.email} autoComplete="off"
                        onChange={(e) => setTeam(team.map((x, j) => (j === i ? { ...x, email: e.target.value } : x)))} /></label>
                      <label className="field">Password<input type="text" minLength={8} value={m.password} autoComplete="off" placeholder="at least 8 characters"
                        onChange={(e) => setTeam(team.map((x, j) => (j === i ? { ...x, password: e.target.value } : x)))} /></label>
                      <button type="button" className="ghost" onClick={() => setTeam(team.filter((_, j) => j !== i))} aria-label="Remove this person">Remove</button>
                    </div>
                  ))}
                </div>
                {team.length < 3 && (
                  <button type="button" className="ghost small" style={{ marginTop: 8 }} onClick={() => setTeam([...team, { email: "", password: "" }])}>
                    <Icon name="plus" size={14} /> Add a person
                  </button>
                )}
              </div>
              <div className="row" style={{ marginTop: 16 }}>
                <button className="primary" disabled={busy}>{busy ? "Creating..." : "Create project"}</button>
                <button type="button" className="ghost" onClick={() => setShowForm(false)}>Cancel</button>
              </div>
            </div>
          </form>
        )}

        {error && <div className="error" role="alert">{error}</div>}

        {projects && projects.length > 0 && (
          <div className="toolbar-row">
            <div className="search">
              <Icon name="search" size={15} />
              <input placeholder="Search name, client, address" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search projects" />
            </div>
            <div className="seg" role="group" aria-label="Filter">
              {FILTERS.map((f) => (
                <button key={f.id} className={filter === f.id ? "active" : ""} onClick={() => setFilter(f.id)}>{f.label}</button>
              ))}
            </div>
          </div>
        )}

        {projects === null ? (
          <p className="muted">Loading projects...</p>
        ) : projects.length === 0 ? (
          <div className="empty">
            <h3>No projects yet</h3>
            <p>Create a project, then upload its plan set.</p>
            <button className="primary" onClick={() => setShowForm(true)}><Icon name="plus" size={16} /> New project</button>
          </div>
        ) : shown.length === 0 ? (
          <div className="empty"><p style={{ margin: 0 }}>No projects match. Try another search or filter.</p></div>
        ) : (
          <div className="pj-grid">
            {shown.map((p) => {
              const due = dueText(p.bid_due_date);
              const st = STATUS[p.status] || { label: p.status, cls: "" };
              return (
                <Link key={p.id} href={`/projects/${p.id}`} className="pj-card">
                  <div className="pj-top">
                    <span className="pj-icon" aria-hidden="true"><Icon name="folder" size={20} /></span>
                    <span className={`badge ${st.cls}`}>{st.label}</span>
                  </div>
                  <h3 className="pj-name">{p.name}</h3>
                  <p className="pj-sub">{[p.client, p.address].filter(Boolean).join(" · ") || "No client or address yet"}</p>
                  <div className="pj-foot">
                    <span><b>{p.sheet_count}</b> {p.sheet_count === 1 ? "sheet" : "sheets"}</span>
                    {p.bid_due_date ? (
                      <span className={due && !["won", "lost", "submitted"].includes(p.status) ? `due ${due.cls}` : "muted"}>
                        Bid {new Date(`${p.bid_due_date}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
                        {due && !["won", "lost", "submitted"].includes(p.status) ? ` · ${due.text.toLowerCase()}` : ""}
                      </span>
                    ) : <span className="faint">No bid date</span>}
                  </div>
                </Link>
              );
            })}
          </div>
        )}
      </main>
    </AppShell>
  );
}
