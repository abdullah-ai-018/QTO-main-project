"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AiSheetReview, sheetTypeLabel } from "@/components/ai/Ai";
import ConditionsTable from "@/components/project/ConditionsTable";
import Icon from "@/components/layout/Icon";
import SummaryTable from "@/components/project/SummaryTable";
import AppShell from "@/components/layout/AppShell";
import BatchTakeoff from "@/components/project/BatchTakeoff";
import TextSearch from "@/components/project/TextSearch";
import TrainingData from "@/components/project/TrainingData";
import { api, useAuthedImage, useRequireAuth } from "@/lib/api";
import { dueText, STATUS } from "@/lib/format";
import type { PlanFile, Project, Sheet } from "@/lib/types";

type Tab = "sheets" | "conditions" | "summary";
type SheetFilter = "all" | "plans" | "ceilings" | "other";

function Thumb({ sheet }: { sheet: Sheet }) {
  const url = useAuthedImage(`/sheets/${sheet.id}/thumbnail`);
  return url ? <img className="thumb" src={url} alt={`${sheet.number} thumbnail`} /> : <div className="thumb" />;
}

function scaleBadge(s: Sheet) {
  if (!s.pixels_per_foot) return <span className="badge bad" title="Set a scale before measuring">No scale</span>;
  const cls = s.scale_source === "detected" ? "warn" : s.scale_source === "ai" ? "ai" : "ok";
  const how = { detected: "Read from the sheet text, check it", ai: "Read by AI", preset: "Picked by hand", calibrated: "Calibrated", none: "" }[s.scale_source];
  return <span className={`badge ${cls}`} title={how}>{s.scale_text || "Scaled"}</span>;
}

const kindOf = (s: Sheet): SheetFilter =>
  s.sheet_type === "floor_plan" ? "plans" : s.sheet_type === "reflected_ceiling_plan" ? "ceilings"
    : !s.sheet_type && /plan/i.test(s.title) ? (/ceiling|rcp/i.test(s.title) ? "ceilings" : "plans") : "other";

export default function ProjectPage() {
  const ready = useRequireAuth();
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [files, setFiles] = useState<PlanFile[]>([]);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [tab, setTab] = useState<Tab>("sheets");
  const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false);
  const [over, setOver] = useState(false);
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<SheetFilter>("all");
  const fileInput = useRef<HTMLInputElement>(null);

  const loadSheets = useCallback(async () => {
    const [f, s] = await Promise.all([
      api<PlanFile[]>(`/projects/${id}/files`),
      api<Sheet[]>(`/projects/${id}/sheets`),
    ]);
    setFiles(f);
    setSheets(s);
    return f;
  }, [id]);

  useEffect(() => {
    if (!ready) return;
    api<Project>(`/projects/${id}`).then(setProject).catch((e) => setError(e.message));
    loadSheets().catch((e) => setError(e.message));
  }, [ready, id, loadSheets]);

  // Poll while any file is still being processed.
  const busy = files.some((f) => f.status === "uploaded" || f.status === "processing");
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(() => loadSheets().catch(() => {}), 2000);
    return () => clearInterval(t);
  }, [busy, loadSheets]);

  async function upload(list: FileList | File[] | null) {
    const pdfs = Array.from(list || []).filter((f) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf"));
    if (!pdfs.length) {
      if (list && Array.from(list).length) setError("Only PDF files can be uploaded.");
      return;
    }
    setError("");
    setUploading(true);
    try {
      for (const file of pdfs) {
        const form = new FormData();
        form.append("file", file);
        await api(`/projects/${id}/files`, { form });
      }
      await loadSheets();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  async function removeFile(f: PlanFile) {
    if (!confirm(`Delete "${f.filename}" with all its sheets and takeoff? This cannot be undone.`)) return;
    await api(`/files/${f.id}`, { method: "DELETE" });
    await loadSheets();
  }

  async function removeProject() {
    if (!project || !confirm(`Delete project "${project.name}" with all its plans and takeoff? This cannot be undone.`)) return;
    await api(`/projects/${id}`, { method: "DELETE" });
    window.location.href = "/projects";
  }

  async function setStatus(status: string) {
    setProject(await api<Project>(`/projects/${id}`, { method: "PATCH", body: { status } }));
  }

  const counts = useMemo(() => {
    const c = { all: sheets.length, plans: 0, ceilings: 0, other: 0 };
    sheets.forEach((s) => { c[kindOf(s)] += 1; });
    return c;
  }, [sheets]);
  const shown = sheets.filter((s) => (filter === "all" || kindOf(s) === filter)
    && (!q.trim() || `${s.number} ${s.title}`.toLowerCase().includes(q.trim().toLowerCase())));
  const due = dueText(project?.bid_due_date || null);

  return (
    <AppShell>
      <main className="page">
        <div className="crumbs"><Link href="/projects">Projects</Link></div>
        {project && (
          <div className="page-head">
            <div style={{ minWidth: 0 }}>
              <h1>{project.name}</h1>
              <div className="sub row" style={{ gap: 14, flexWrap: "wrap" }}>
                {project.client && <span>{project.client}</span>}
                {project.address && <span>{project.address}</span>}
                {project.bid_due_date && (
                  <span>Bid due {new Date(`${project.bid_due_date}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
                    {due && !["won", "lost", "submitted"].includes(project.status) && <span className={`due ${due.cls}`}> ({due.text.toLowerCase()})</span>}
                  </span>
                )}
                {!project.client && !project.address && !project.bid_due_date && <span>No client or bid date yet</span>}
              </div>
            </div>
            <span className="spacer" />
            <label className="row small muted" style={{ gap: 8 }}>
              Status
              <select value={project.status} onChange={(e) => setStatus(e.target.value)}>
                {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
              </select>
            </label>
            <button className="ghost danger" onClick={removeProject}><Icon name="trash" size={15} /> Delete</button>
          </div>
        )}

        <div className="tabs" role="tablist">
          {([["sheets", "Sheets"], ["conditions", "Wall types & conditions"], ["summary", "Quantities & export"]] as [Tab, string][]).map(([t, label]) => (
            <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>
              {label}{t === "sheets" && <span className="count">{sheets.length}</span>}
            </button>
          ))}
        </div>
        {error && <div className="error" role="alert">{error}</div>}

        {tab === "sheets" && (
          <>
            <div
              className={`dropzone ${over ? "over" : ""}`}
              style={{ marginBottom: 16 }}
              onDragOver={(e) => { e.preventDefault(); setOver(true); }}
              onDragLeave={() => setOver(false)}
              onDrop={(e) => { e.preventDefault(); setOver(false); upload(e.dataTransfer.files); }}
            >
              <Icon name="upload" size={22} className="muted" />
              <div style={{ flex: 1 }}>
                <div style={{ fontWeight: 600 }}>{uploading ? "Uploading..." : "Drop plan PDFs here"}</div>
                <div className="xs muted">Every page becomes a sheet. Sheet numbers, titles and scales are read for you.</div>
              </div>
              <input ref={fileInput} type="file" accept="application/pdf,.pdf" multiple hidden onChange={(e) => upload(e.target.files)} />
              <button className="primary" disabled={uploading} onClick={() => fileInput.current?.click()}>Choose files</button>
            </div>

            {files.length > 0 && (
              <table className="list" style={{ marginBottom: 20 }}>
                <tbody>
                  {files.map((f) => (
                    <tr key={f.id}>
                      <td><Icon name="sheets" size={15} className="faint" /> <span style={{ marginLeft: 6 }}>{f.filename}</span></td>
                      <td className="muted small hide-sm num">{(f.size_bytes / 1024 / 1024).toFixed(1)} MB</td>
                      <td>
                        {f.status === "ready" && <span className="badge ok">{f.page_count} sheets ready</span>}
                        {f.status === "failed" && <span className="badge bad" title={f.error || ""}>Could not read this PDF</span>}
                        {(f.status === "uploaded" || f.status === "processing") && (
                          <span className="badge warn">Reading pages {f.page_count ? `${f.pages_done} of ${f.page_count}` : "..."}</span>
                        )}
                      </td>
                      <td className="num"><button className="ghost danger small" onClick={() => removeFile(f)}>Delete</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}

            {sheets.length > 0 && !busy && (
              <AiSheetReview projectId={id} sheets={sheets} onApplied={() => loadSheets().catch(() => {})} />
            )}
            {!busy && <BatchTakeoff projectId={id} plans={sheets.filter((s) => kindOf(s) === "plans")} />}
            {sheets.length > 0 && <TextSearch projectId={id} />}

            {sheets.length === 0 ? (
              !files.length && (
                <div className="empty">
                  <h3>No sheets yet</h3>
                  <p>Upload the architectural set to start measuring.</p>
                </div>
              )
            ) : (
              <>
                <div className="toolbar-row">
                  <div className="seg" role="group" aria-label="Sheet type">
                    {([["all", "All"], ["plans", "Floor plans"], ["ceilings", "Ceiling plans"], ["other", "Other"]] as [SheetFilter, string][]).map(([k, label]) => (
                      <button key={k} className={filter === k ? "active" : ""} onClick={() => setFilter(k)}>
                        {label} <span className="xs" style={{ opacity: .7 }}>{counts[k]}</span>
                      </button>
                    ))}
                  </div>
                  <div className="search">
                    <Icon name="search" size={15} />
                    <input placeholder="Sheet number or title" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search sheets" />
                  </div>
                </div>
                <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(210px, 1fr))" }}>
                  {shown.map((s) => (
                    <Link key={s.id} href={`/projects/${id}/sheets/${s.id}`} className="sheet-card">
                      <Thumb sheet={s} />
                      <div className="meta">
                        <div className="num-title">
                          <strong>{s.number}</strong>
                          <span className="spacer" />
                          {scaleBadge(s)}
                        </div>
                        <div className="small muted condensed" style={{ minHeight: 19, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {s.title || "Untitled"}
                        </div>
                        {(s.sheet_type || s.walls_complete) && (
                          <div className="row" style={{ gap: 4 }}>
                            {s.sheet_type && <span className="badge">{sheetTypeLabel(s.sheet_type)}</span>}
                            {s.walls_complete && <span className="badge ok">Walls done</span>}
                          </div>
                        )}
                      </div>
                    </Link>
                  ))}
                </div>
                {!shown.length && <div className="empty"><p style={{ margin: 0 }}>No sheets match.</p></div>}
              </>
            )}
          </>
        )}

        {tab === "conditions" && <ConditionsTable projectId={id} />}
        {tab === "summary" && project && (
          <>
            <SummaryTable project={project} onProjectChange={setProject} />
            <TrainingData projectId={id} />
          </>
        )}
      </main>
    </AppShell>
  );
}
