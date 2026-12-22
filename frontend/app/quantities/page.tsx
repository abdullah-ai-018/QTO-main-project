"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import type { DashboardData } from "@/components/dashboard/data";
import HomeShell, { EmptyState } from "@/components/dashboard/HomeShell";
import { api, downloadFile } from "@/lib/api";

const REFRESH_MS = 15000;

/** What every project has measured so far, with its Excel, CSV and marked-up PDF a click away. */
export default function QuantitiesPage() {
  const [stats, setStats] = useState<DashboardData | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [q, setQ] = useState("");
  const load = useCallback(() => { api<DashboardData>("/dashboard").then(setStats).catch((e) => setError(e.message)); }, []);
  useEffect(() => { load(); }, [load]);
  const processing = stats ? stats.projects.reduce((n, p) => n + p.processing, 0) : 0;
  useEffect(() => {
    if (!processing) return;
    const t = window.setInterval(load, REFRESH_MS);
    return () => window.clearInterval(t);
  }, [processing, load]);

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (stats?.projects || []).filter((p) => !needle || p.name.toLowerCase().includes(needle));
  }, [stats, q]);
  const total = rows.reduce((t, p) => ({ walls: t.walls + p.walls, length: t.length + p.length_ft }), { walls: 0, length: 0 });

  async function get(id: string, kind: "xlsx" | "csv" | "pdf") {
    setBusy(`${id}-${kind}`);
    setError("");
    try {
      await downloadFile(`/projects/${id}/export.${kind}`, kind === "pdf" ? "annotated-plans.pdf" : `takeoff.${kind}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  return (
    <HomeShell active="quantities" title="Quantities" processing={processing} query={q} onQuery={setQ} onCreated={load}>
      {({ canCreate, openForm }) => (
        <>
          {error && <div className="ph-error" role="alert">{error}</div>}
          {stats && rows.length === 0 ? (
            <EmptyState title={q.trim() ? "No quantities found" : "No quantities yet"}
              text={q.trim() ? "Nothing matches your search." : "Trace a wall on a plan and its quantities appear here."}
              onNew={canCreate ? () => openForm() : undefined} />
          ) : (
            <div className="ph-wrap">
              <table className="ph-table">
                <thead>
                  <tr><th>Project</th><th className="num">Walls traced</th><th className="num">Length (ft)</th><th style={{ textAlign: "right" }}>Download</th></tr>
                </thead>
                <tbody>
                  {rows.map((p) => (
                    <tr key={p.id}>
                      <td><Link href={`/projects/${p.id}?tab=summary`}>{p.name}</Link></td>
                      <td className="num">{p.walls}</td>
                      <td className="num">{Math.round(p.length_ft).toLocaleString()}</td>
                      <td>
                        {p.trade === "roofing" ? (
                          <span className="ph-pill">Roofing Doc Intake (Phase 1)</span>
                        ) : (
                          <div className="ph-acts">
                            {(["xlsx", "csv", "pdf"] as const).map((k) => (
                              <button key={k} type="button" className="ph-act" disabled={!p.walls || busy === `${p.id}-${k}`}
                                title={p.walls ? `Download the ${k === "pdf" ? "marked-up plans PDF" : k === "xlsx" ? "Excel takeoff" : "CSV takeoff"}` : "Nothing is traced in this project yet"}
                                onClick={() => void get(p.id, k)}>{busy === `${p.id}-${k}` ? "…" : k === "xlsx" ? "Excel" : k.toUpperCase()}</button>
                            ))}
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
                <tfoot><tr><td>Total</td><td className="num">{total.walls}</td><td className="num">{Math.round(total.length).toLocaleString()}</td><td /></tr></tfoot>
              </table>
            </div>
          )}
        </>
      )}
    </HomeShell>
  );
}
