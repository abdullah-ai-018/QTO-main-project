"use client";

import { useEffect, useMemo, useState } from "react";
import type { Project } from "@/lib/types";
import { STATUS } from "@/lib/format";

/** A number that counts up once when it first shows. */
export function CountUp({ value }: { value?: number }) {
  const [shown, setShown] = useState(0);
  useEffect(() => {
    if (value === undefined) return;
    let frame = 0;
    const start = performance.now();
    const tick = (now: number) => {
      const k = Math.min(1, (now - start) / 1100);
      setShown(Math.round(value * (1 - Math.pow(1 - k, 3))));
      if (k < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return <>{value === undefined ? "–" : shown.toLocaleString()}</>;
}

const STATUS_COLOR: Record<string, string> = {
  draft: "#8a8f98", in_progress: "#4fd1c5", submitted: "#a78bfa", won: "#f5c400", lost: "#f87171",
};

/** Glass side panel: the totals and a donut of the bids by status. */
export function OverviewPanel({ projects, onNew }: { projects?: Project[]; onNew: () => void }) {
  const counts = useMemo(() => {
    const out: Record<string, number> = {};
    (projects || []).forEach((p) => { out[p.status] = (out[p.status] || 0) + 1; });
    return out;
  }, [projects]);
  const total = projects?.length ?? 0;
  const open = projects ? projects.filter((p) => !["won", "lost"].includes(p.status)).length : undefined;
  const sheets = projects ? projects.reduce((n, p) => n + p.sheet_count, 0) : undefined;
  const R = 46, C = 2 * Math.PI * R;
  let offset = 0;
  const slices = Object.keys(STATUS).filter((k) => counts[k]).map((k) => {
    const len = (counts[k] / Math.max(total, 1)) * C;
    const slice = { k, len, offset };
    offset += len;
    return slice;
  });
  return (
    <aside className="cl-glass cl-side" aria-label="Overview">
      <div className="cl-side-brand">
        <span className="cl-orb-mini" aria-hidden="true" />
        <span className="cl-eyebrow">Overview</span>
      </div>
      <div className="cl-kpis">
        <div className="cl-kpi" style={{ animationDelay: ".05s" }}><span>Projects</span><b><CountUp value={projects?.length} /></b></div>
        <div className="cl-kpi" style={{ animationDelay: ".12s" }}><span>Open bids</span><b><CountUp value={open} /></b></div>
        <div className="cl-kpi" style={{ animationDelay: ".19s" }}><span>Plan sheets</span><b><CountUp value={sheets} /></b></div>
      </div>
      <div className="cl-donut-wrap">
        <svg viewBox="0 0 120 120" className="cl-donut" aria-hidden="true">
          <circle cx="60" cy="60" r={R} className="cl-donut-track" />
          {slices.map((s) => (
            <circle key={s.k} cx="60" cy="60" r={R} className="cl-donut-slice"
              stroke={STATUS_COLOR[s.k]} strokeDasharray={`${s.len} ${C}`} strokeDashoffset={-s.offset} />
          ))}
        </svg>
        <div className="cl-donut-mid"><b><CountUp value={total} /></b><span>bids</span></div>
      </div>
      <ul className="cl-legend">
        {Object.keys(STATUS).map((k) => (
          <li key={k}><i style={{ background: STATUS_COLOR[k] }} />{STATUS[k].label}<b>{counts[k] || 0}</b></li>
        ))}
      </ul>
      <button type="button" className="cl-cta" onClick={onNew}>+ New project</button>
    </aside>
  );
}

/** Bar chart of the largest projects by plan sheets. */
export function SheetsChart({ projects }: { projects?: Project[] }) {
  const top = useMemo(() => [...(projects || [])].sort((a, b) => b.sheet_count - a.sheet_count).slice(0, 8), [projects]);
  const max = Math.max(1, ...top.map((p) => p.sheet_count));
  return (
    <section className="cl-glass cl-chart" aria-label="Plan sheets by project">
      <header><span className="cl-eyebrow">Plan sheets</span><h3>Biggest projects</h3></header>
      {top.length === 0 ? <p className="cl-muted">Add a project and its sheets will show here.</p> : (
        <div className="cl-bars">
          {top.map((p, i) => (
            <div className="cl-bar-col" key={p.id} title={`${p.name}: ${p.sheet_count} sheets`}>
              <span className="cl-bar-val">{p.sheet_count}</span>
              <div className="cl-bar" style={{ height: `${Math.max(6, (p.sheet_count / max) * 100)}%`, animationDelay: `${i * 0.06}s` }} />
              <span className="cl-bar-name">{p.name}</span>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
