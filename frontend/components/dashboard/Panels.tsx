"use client";

import Link from "next/link";
import { useState } from "react";
import type { Project } from "@/lib/types";
import { STATUS } from "@/lib/format";
import DashIcon from "./Icons";
import type { Attention, DashboardData } from "./data";

const TABS = [
  { id: "all", label: "Needs attention", kinds: null },
  { id: "due", label: "Due", kinds: ["due"] },
  { id: "scale", label: "Scales", kinds: ["scale"] },
  { id: "problems", label: "Problems", kinds: ["failed", "review", "processing"] },
] as const;

/** The projects that need a look, most urgent first. */
export function AttentionTable({ items, projects, rows }: { items: Attention[]; projects: Project[]; rows: DashboardData["projects"] }) {
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("all");
  const pick = (kinds: readonly string[] | null) => items.filter((i) => !kinds || kinds.includes(i.kind));
  const shown = pick(TABS.find((t) => t.id === tab)!.kinds).slice(0, 5);
  return (
    <section className="dx-card dx-glass dx-attention" aria-label="Needs attention">
      <div className="dx-tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t.id} type="button" role="tab" aria-selected={tab === t.id} className={tab === t.id ? "on" : ""} onClick={() => setTab(t.id)}>
            {t.label} <em>{pick(t.kinds).length}</em>
          </button>
        ))}
      </div>
      <div className="dx-table">
        <div className="dx-tr head"><span>Project</span><span>Stage</span><span>What to do</span><span>Sheets</span></div>
        {shown.map((item, i) => {
          const project = projects.find((p) => p.id === item.project_id);
          return (
            <Link key={`${tab}-${item.project_id}`} href={`/projects/${item.project_id}`} className="dx-tr" style={{ animationDelay: `${i * 60}ms` }}>
              <span><b>{item.name}</b><small>{project?.client || "No client yet"}</small></span>
              <span>{STATUS[project?.status || ""]?.label || project?.status}</span>
              <span><em className={`dx-tag ${item.kind}`}>{item.label}</em></span>
              <span>{rows.find((r) => r.id === item.project_id)?.sheets ?? 0}</span>
            </Link>
          );
        })}
        {shown.length === 0 && <p className="dx-empty">Nothing here. Everything is in order.</p>}
      </div>
    </section>
  );
}

/** The assistant's card: what to look at first, from the same list as the table. */
export function AssistantCard({ items, loading }: { items: Attention[]; loading: boolean }) {
  const [skipped, setSkipped] = useState(0);
  const item = items.length ? items[skipped % items.length] : null;
  return (
    <section className="dx-card dx-glass dx-assistant" aria-label="Assistant">
      <div className="dx-orb" aria-hidden="true">
        <span /><span /><span />
        <img src="/assistant-logo-cl.png" alt="" />
      </div>
      <h3>Assistant</h3>
      <p className="dx-insight" key={item?.project_id || "none"}>
        {loading ? "Reading your projects…" : item
          ? <><b>{item.name}</b>: {item.label.toLowerCase()}. {items.length > 1 ? `${items.length - 1} more after this one.` : "It is the only one."}</>
          : "Everything is in order. Add a project or upload a plan set to carry on."}
      </p>
      {item && (
        <div className="dx-actions">
          <Link className="dx-btn" href={`/projects/${item.project_id}`}>Open it <DashIcon name="arrow" size={14} /></Link>
          {items.length > 1 && <button type="button" className="dx-btn quiet" onClick={() => setSkipped((n) => n + 1)}>Next</button>}
        </div>
      )}
    </section>
  );
}
