"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import type { DashboardData } from "@/components/dashboard/data";
import DashIcon from "@/components/dashboard/Icons";
import HomeShell, { EmptyState } from "@/components/dashboard/HomeShell";
import { api } from "@/lib/api";
import { dueText, STATUS } from "@/lib/format";
import type { Project } from "@/lib/types";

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

const FILTER_LABELS: [string, string][] = [["open", "Open"], ["all", "All"], ["closed", "Closed"], ["due", "Due soon"], ["won", "Won"], ["lost", "Lost"]];

export default function ProjectsPage() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [stats, setStats] = useState<DashboardData | null>(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState("open");
  const [tradeFilter, setTradeFilter] = useState<"all" | "drywall" | "roofing">("all");

  const load = useCallback(() => {
    api<Project[]>("/projects").then(setProjects).catch((e) => setError(e.message));
    api<DashboardData>("/dashboard").then(setStats).catch((e) => setError(e.message));
  }, []);
  useEffect(() => { load(); }, [load]);

  const processing = stats ? stats.projects.reduce((n, p) => n + p.processing, 0) : 0;
  useEffect(() => {
    if (!processing) return;
    const timer = window.setInterval(load, REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [processing, load]);

  const all = useMemo(() => projects || [], [projects]);
  const shown = useMemo(() => {
    if (projects === null) return null;
    const needle = q.trim().toLowerCase();
    return all
      .filter((p) => (needle ? true : matches(p, filter))) // a search looks through every project
      .filter((p) => tradeFilter === "all" || (p.trade === "roofing" ? "roofing" : "drywall") === tradeFilter)
      .filter((p) => !needle || `${p.name} ${p.client} ${p.address}`.toLowerCase().includes(needle))
      .sort((a, b) => (a.bid_due_date || "9999").localeCompare(b.bid_due_date || "9999"));
  }, [projects, all, q, filter, tradeFilter]);

  const counts: Record<string, number> = {
    all: all.length,
    open: all.filter(isOpen).length,
    closed: all.filter((p) => !isOpen(p)).length,
    due: all.filter(dueSoon).length,
    won: all.filter((p) => p.status === "won").length,
    lost: all.filter((p) => p.status === "lost").length,
  };

  return (
    <HomeShell active="projects" title="Projects" processing={processing} query={q} onQuery={setQ} onCreated={load}>
      {({ canCreate, openForm }) => (
        <>
          {error && <div className="ph-error" role="alert">{error}</div>}
          {projects !== null && all.length === 0 ? (
            <EmptyState title="No projects yet" text="Create your first project and upload drawings to get started with AI Takeoff."
              onNew={canCreate ? () => openForm() : undefined} hint="or drop a plan PDF anywhere on this page" />
          ) : (
            <>
              <div className="ph-bar">
                <div className="ph-chips" role="group" aria-label="Filter">
                  {FILTER_LABELS.map(([id, label]) => (
                    <button key={id} type="button" className={filter === id ? "on" : ""} aria-pressed={filter === id}
                      onClick={() => { setFilter(id); setQ(""); }}>{label}<em>{counts[id] ?? 0}</em></button>
                  ))}
                </div>
                <div className="ph-trade-tabs" role="group" aria-label="Filter by trade">
                  {([["all", "All Trades"], ["drywall", "Drywall"], ["roofing", "Roofing"]] as const).map(([id, label]) => (
                    <button key={id} type="button" className={tradeFilter === id ? "on" : ""} aria-pressed={tradeFilter === id}
                      onClick={() => setTradeFilter(id)}>{label}</button>
                  ))}
                </div>
              </div>
              {shown === null && <p className="ph-none">Loading projects…</p>}
              {shown && shown.length === 0 && (
                <EmptyState title="No projects here" text={q.trim() ? "Nothing matches your search." : "No project is in this group yet."}
                  onNew={canCreate ? () => openForm() : undefined} />
              )}
              <div className="ph-list">
                {shown?.map((p) => {
                  const due = dueText(p.bid_due_date);
                  const live = due && !["won", "lost", "submitted"].includes(p.status);
                  const countText = `${p.sheet_count} ${p.trade === "roofing" ? (p.sheet_count === 1 ? "page" : "pages") : (p.sheet_count === 1 ? "sheet" : "sheets")}`;
                  return (
                    <Link key={p.id} href={`/projects/${p.id}`} className="ph-card" title={p.name}>
                      <div className="ph-card-top">
                        <i><DashIcon name="projects" size={18} /></i>
                        <div style={{ flex: 1, minWidth: 0 }}>
                          <div className="ph-card-head">
                            <b>{p.name}</b>
                            <span className={`ph-trade ${p.trade === "roofing" ? "roofing" : ""}`}>
                              {p.trade === "roofing" ? "Roofing" : "Drywall"}
                            </span>
                          </div>
                          <div className="ph-card-client">{[p.client, p.address].filter(Boolean).join(" · ") || "No client yet"}</div>
                        </div>
                      </div>
                      <div className="ph-card-foot">
                        <span>
                          {countText} · {STATUS[p.status]?.label || p.status}
                          {live && <span className="due"> · {due.text.toLowerCase()}</span>}
                        </span>
                        <span className="ph-card-go" aria-hidden="true">Open →</span>
                      </div>
                    </Link>
                  );
                })}
              </div>
            </>
          )}
        </>
      )}
    </HomeShell>
  );
}
