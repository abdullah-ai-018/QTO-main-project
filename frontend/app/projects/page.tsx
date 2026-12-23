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
const TRADE_FILTERS: [string, string][] = [["all", "All trades"], ["drywall", "Drywall"], ["flooring", "Flooring"], ["roofing", "Roofing"]];
const TRADE_NAMES: Record<string, string> = { drywall: "Drywall", flooring: "Flooring", roofing: "Roofing" };

export default function ProjectsPage() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [stats, setStats] = useState<DashboardData | null>(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState("open");
  const [tradeFilter, setTradeFilter] = useState("all");
  const [sortBy, setSortBy] = useState<"due" | "updated" | "name" | "sheets">("due");

  const load = useCallback(() => {
    api<Project[]>("/projects").then(setProjects).catch((e) => setError(e.message));
    api<DashboardData>("/dashboard").then(setStats).catch((e) => setError(e.message));
  }, []);
  useEffect(() => { load(); }, [load]);

  const processingByProject = useMemo(() => {
    const map: Record<string, number> = {};
    for (const p of stats?.projects || []) map[p.id] = p.processing;
    return map;
  }, [stats]);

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
      .filter((p) => tradeFilter === "all" || (p.trades || ["drywall"]).includes(tradeFilter))
      .filter((p) => !needle || `${p.name} ${p.client} ${p.address}`.toLowerCase().includes(needle))
      .sort((a, b) => {
        if (sortBy === "updated") return (b.updated_at || "").localeCompare(a.updated_at || "");
        if (sortBy === "name") return a.name.localeCompare(b.name);
        if (sortBy === "sheets") return b.sheet_count - a.sheet_count;
        return (a.bid_due_date || "9999").localeCompare(b.bid_due_date || "9999");
      });
  }, [projects, all, q, filter, tradeFilter, sortBy]);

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
                    <button key={id} type="button" className={`ph-chip ${filter === id ? "on" : ""}`} aria-pressed={filter === id}
                      onClick={() => { setFilter(id); setQ(""); }}>{label}<em>{counts[id] ?? 0}</em></button>
                  ))}
                </div>
                <div className="ph-controls">
                  <div className="ph-trade-seg" role="group" aria-label="Trade filter">
                    {TRADE_FILTERS.map(([tid, tlabel]) => (
                      <button key={tid} type="button" className={tradeFilter === tid ? "on" : ""} aria-pressed={tradeFilter === tid}
                        onClick={() => setTradeFilter(tid)}>{tlabel}</button>
                    ))}
                  </div>
                  <select className="ph-sort" aria-label="Sort projects" value={sortBy} onChange={(e) => setSortBy(e.target.value as typeof sortBy)}>
                    <option value="due">Sort: Bid due</option>
                    <option value="updated">Sort: Recent</option>
                    <option value="sheets">Sort: Sheets</option>
                    <option value="name">Sort: Name</option>
                  </select>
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
                  const statusMeta = STATUS[p.status] || { label: p.status, cls: "" };
                  const trades = p.trades?.length ? p.trades : ["drywall"];
                  const sub = [p.client, p.address].filter(Boolean).join(" · ");
                  const procCount = processingByProject[p.id] || 0;
                  return (
                    <Link key={p.id} href={`/projects/${p.id}`} className="ph-card" title={p.name}>
                      <div className="ph-card-top">
                        <span className="ph-card-ico"><DashIcon name="projects" size={17} /></span>
                        <div className="ph-card-tags">
                          {procCount > 0 && <span className="ph-card-proc">Processing</span>}
                          {trades.map((tr) => (
                            <span key={tr} className={`ph-trade-tag ${tr}`}>{TRADE_NAMES[tr] || tr}</span>
                          ))}
                        </div>
                      </div>
                      <div className="ph-card-body">
                        <div className="ph-card-title">{p.name}</div>
                        <div className={`ph-card-sub ${sub ? "" : "is-empty"}`}>{sub || "No client assigned"}</div>
                      </div>
                      <div className="ph-card-foot">
                        <div className="ph-card-meta">
                          <span className={`ph-card-sheets ${p.sheet_count === 0 ? "zero" : ""}`}>
                            {p.sheet_count} {p.sheet_count === 1 ? "sheet" : "sheets"}
                          </span>
                          <span className={`ph-card-status ${statusMeta.cls}`}>{statusMeta.label}</span>
                        </div>
                        {live && due && (
                          <span className={`ph-card-due ${due.cls}`}>{due.text}</span>
                        )}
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
