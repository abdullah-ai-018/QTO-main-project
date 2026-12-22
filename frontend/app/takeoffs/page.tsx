"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import type { DashProject, DashboardData } from "@/components/dashboard/data";
import HomeShell, { EmptyState } from "@/components/dashboard/HomeShell";
import { api } from "@/lib/api";

const REFRESH_MS = 15000;

function state(p: DashProject): { text: string; tone: string } {
  if (p.failed_pdfs || p.analysis_failed) return { text: "Needs a retry", tone: "bad" };
  if (p.processing) return { text: "Processing", tone: "busy" };
  if (p.to_review) return { text: `${p.to_review} to review`, tone: "busy" };
  if (!p.pdfs) return { text: "No PDF yet", tone: "" };
  return { text: "Ready", tone: "ok" };
}

/** Every project's takeoff at a glance: how far it got and what is left. */
export default function TakeoffsPage() {
  const [stats, setStats] = useState<DashboardData | null>(null);
  const [error, setError] = useState("");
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

  return (
    <HomeShell active="takeoffs" title="Takeoffs" processing={processing} query={q} onQuery={setQ} onCreated={load}>
      {({ canCreate, openForm }) => (
        <>
          {error && <div className="ph-error" role="alert">{error}</div>}
          {stats && rows.length === 0 ? (
            <EmptyState title={q.trim() ? "No takeoffs found" : "No takeoffs yet"}
              text={q.trim() ? "Nothing matches your search." : "Create a project and upload its drawings. Its takeoff appears here."}
              onNew={canCreate ? () => openForm() : undefined} />
          ) : (
            <div className="ph-wrap">
              <table className="ph-table">
                <thead>
                  <tr><th>Project</th><th className="num">PDFs</th><th className="num">Sheets</th><th className="num">Floor plans</th>
                    <th className="num">Scale verified</th><th className="num">Wall tags</th><th className="num">Walls traced</th>
                    <th className="num">Length (ft)</th><th>Status</th></tr>
                </thead>
                <tbody>
                  {rows.map((p) => {
                    const st = state(p);
                    return (
                      <tr key={p.id}>
                        <td>
                          <Link href={`/projects/${p.id}`}>{p.name}</Link>
                          <span className={`ph-trade ${p.trade === "roofing" ? "roofing" : ""}`}>
                            {p.trade === "roofing" ? "Roofing" : "Drywall"}
                          </span>
                        </td>
                        <td className="num">{p.pdfs}</td><td className="num">{p.sheets}</td><td className="num">{p.floor_plans}</td>
                        <td className="num">{p.verified}</td><td className="num">{p.marks}</td><td className="num">{p.walls}</td>
                        <td className="num">{Math.round(p.length_ft).toLocaleString()}</td>
                        <td><span className={`ph-pill ${st.tone}`}>{st.text}</span></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </HomeShell>
  );
}
