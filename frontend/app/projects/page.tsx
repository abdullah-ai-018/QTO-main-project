"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import Icon from "@/components/layout/Icon";
import AppShell from "@/components/layout/AppShell";
import { api, useRequireAuth } from "@/lib/api";
import { dueText, STATUS } from "@/lib/format";
import type { Project } from "@/lib/types";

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
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["id"]>("open");

  useEffect(() => {
    if (ready) api<Project[]>("/projects").then(setProjects).catch((e) => setError(e.message));
  }, [ready]);

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const p = await api<Project>("/projects", { body: { ...form, bid_due_date: form.bid_due_date || null } });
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
        <div className="page-head">
          <div>
            <h1>Projects</h1>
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
          <table className="list">
            <thead>
              <tr>
                <th>Project</th>
                <th className="hide-sm">Client</th>
                <th>Bid due</th>
                <th className="num hide-sm">Sheets</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((p) => {
                const due = dueText(p.bid_due_date);
                const st = STATUS[p.status] || { label: p.status, cls: "" };
                return (
                  <tr key={p.id} className="link">
                    <td>
                      <Link className="title stretched" href={`/projects/${p.id}`}>{p.name}</Link>
                      {p.address && <div className="xs muted">{p.address}</div>}
                    </td>
                    <td className="hide-sm">{p.client || <span className="faint">None</span>}</td>
                    <td>
                      {p.bid_due_date ? (
                        <>
                          <div>{new Date(`${p.bid_due_date}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" })}</div>
                          {due && !["won", "lost", "submitted"].includes(p.status) && <div className={`xs due ${due.cls}`}>{due.text}</div>}
                        </>
                      ) : <span className="faint">Not set</span>}
                    </td>
                    <td className="num hide-sm">{p.sheet_count}</td>
                    <td><span className={`badge ${st.cls}`}>{st.label}</span></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </main>
    </AppShell>
  );
}
