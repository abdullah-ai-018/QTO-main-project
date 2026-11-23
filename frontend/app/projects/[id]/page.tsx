"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ConditionsTable from "@/components/project/ConditionsTable";
import Icon from "@/components/layout/Icon";
import SummaryTable from "@/components/project/SummaryTable";
import AppShell from "@/components/layout/AppShell";
import ProcessingOverlay from "@/components/project/ProcessingOverlay";
import TeamPanel from "@/components/project/TeamPanel";
import TextSearch from "@/components/project/TextSearch";
import TrainingData from "@/components/project/TrainingData";
import WallDocuments, { type WallDocumentStatus } from "@/components/project/WallDocuments";
import { api, useAuthedImage, useRequireAuth } from "@/lib/api";
import { dueText, sheetTypeLabel, STATUS } from "@/lib/format";
import type { PlanFile, Project, Sheet } from "@/lib/types";

type Tab = "sheets" | "conditions" | "summary" | "team";
type SheetFilter = "all" | "plans" | "ceilings" | "other";

function Thumb({ sheet }: { sheet: Sheet }) {
  const url = useAuthedImage(`/sheets/${sheet.id}/thumbnail`);
  return url ? <img className="thumb" src={url} alt={`${sheet.number} thumbnail`} /> : <div className="thumb" />;
}

function scaleBadge(s: Sheet) {
  if (s.scale_verified && s.pixels_per_foot) {
    return <span className="badge ok" title="Verified scale">{s.scale_text || "Verified scale"}</span>;
  }
  return <span className="badge warn" title={s.scale_text || "Set a scale before annotating"}>Verify scale</span>;
}

const kindOf = (sheetType: string | null): SheetFilter =>
  sheetType === "floor_plan" ? "plans" : sheetType === "reflected_ceiling_plan" ? "ceilings" : "other";

export default function ProjectPage() {
  const ready = useRequireAuth();
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [files, setFiles] = useState<PlanFile[]>([]);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [workflows, setWorkflows] = useState<WallDocumentStatus[]>([]);
  const [workflowError, setWorkflowError] = useState("");
  const [tab, setTab] = useState<Tab>("sheets");
  const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false);
  const [over, setOver] = useState(false);
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<SheetFilter>("all");
  const fileInput = useRef<HTMLInputElement>(null);
  const replaceInput = useRef<HTMLInputElement>(null);
  const replacing = useRef<PlanFile | null>(null);
  const [wantUpload, setWantUpload] = useState(false);
  const [uploadedHere, setUploadedHere] = useState(false); // this person started the upload, so they wait behind the popup

  const loadSheets = useCallback(async () => {
    const [f, s] = await Promise.all([
      api<PlanFile[]>(`/projects/${id}/files`),
      api<Sheet[]>(`/projects/${id}/sheets`),
    ]);
    setFiles(f);
    setSheets(s);
    return f;
  }, [id]);

  const loadWorkflow = useCallback(async () => {
    const result = await api<{ files: WallDocumentStatus[] }>(`/projects/${id}/wall-workflow`);
    setWorkflows(result.files);
    setWorkflowError("");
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

  const fileStates = files.map((f) => `${f.id}:${f.status}`).join(",");
  useEffect(() => {
    if (!ready || !fileStates) return;
    loadWorkflow().catch((e: Error) => setWorkflowError(e.message));
  }, [ready, fileStates, loadWorkflow]);

  const analyzing = workflows.some((workflow) => workflow.status === "queued" || workflow.status === "running");
  useEffect(() => {
    if (!analyzing) return;
    const timer = setInterval(() => loadWorkflow().catch((e: Error) => setWorkflowError(e.message)), 2500);
    return () => clearInterval(timer);
  }, [analyzing, loadWorkflow]);

  async function upload(list: FileList | File[] | null) {
    const pdfs = Array.from(list || []).filter((f) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf"));
    if (!pdfs.length) {
      if (list && Array.from(list).length) setError("Only PDF files can be uploaded.");
      return;
    }
    setError("");
    setUploading(true);
    setUploadedHere(true);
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

  // Opened from the viewer's "Upload PDF": show the upload area.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("upload") === "1") setWantUpload(true);
  }, []);

  /** A PDF went wrong: upload the corrected one, and only when that worked remove the old one. */
  async function replaceFile(list: FileList | null) {
    const old = replacing.current;
    const file = list?.[0];
    if (replaceInput.current) replaceInput.current.value = "";
    if (!old || !file) return;
    if (!confirm(`Replace "${old.filename}" with "${file.name}"? The old PDF, its sheets and everything traced on them are deleted. This cannot be undone.`)) return;
    setError("");
    setUploading(true);
    setUploadedHere(true);
    try {
      const form = new FormData();
      form.append("file", file);
      await api(`/projects/${id}/files`, { form });
      await api(`/files/${old.id}`, { method: "DELETE" });
      await loadSheets();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setUploading(false);
      replacing.current = null;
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

  const pageKinds = useMemo(() => new Map(workflows.flatMap((workflow) => workflow.pages)
    .filter((p) => p.kind).map((p) => [p.sheet_id, p.kind])), [workflows]);
  const counts = useMemo(() => {
    const c = { all: sheets.length, plans: 0, ceilings: 0, other: 0 };
    sheets.forEach((s) => { c[kindOf(pageKinds.get(s.id) || s.sheet_type)] += 1; });
    return c;
  }, [sheets, pageKinds]);
  const shown = sheets.filter((s) => (filter === "all" || kindOf(pageKinds.get(s.id) || s.sheet_type) === filter)
    && (!q.trim() || `${s.number} ${s.title}`.toLowerCase().includes(q.trim().toLowerCase())));
  const due = dueText(project?.bid_due_date || null);

  return (
    <AppShell>
      <ProcessingOverlay projectId={id} files={files} workflows={workflows} uploading={uploading} modal={uploadedHere} />
      <main className="page">
        <div className="crumbs"><Link href="/projects">Projects</Link></div>
        {project && (
          <div className="page-head pj-banner">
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
          {([["sheets", "Sheets"], ["conditions", "Wall types & conditions"], ["summary", "Quantities & export"], ["team", "People"]] as [Tab, string][]).map(([t, label]) => (
            <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>
              {label}{t === "sheets" && <span className="count">{sheets.length}</span>}
            </button>
          ))}
        </div>
        {error && <div className="error" role="alert">{error}</div>}

        {tab === "sheets" && (
          <>
            <div
              className={`dropzone ${over || wantUpload ? "over" : ""}`}
              style={{ marginBottom: 16 }}
              onDragOver={(e) => { e.preventDefault(); setOver(true); }}
              onDragLeave={() => setOver(false)}
              onDrop={(e) => { e.preventDefault(); setOver(false); upload(e.dataTransfer.files); }}
            >
              <Icon name="upload" size={22} className="muted" />
              <div style={{ flex: 1 }}>
                <div style={{ fontWeight: 600 }}>{uploading ? "Uploading..." : "Drop plan PDFs here"}</div>
                <div className="xs muted">Each PDF page becomes a sheet. Verify the scale on each floor plan before annotating.</div>
              </div>
              <input ref={fileInput} type="file" accept="application/pdf,.pdf" multiple hidden onChange={(e) => upload(e.target.files)} />
              <button className="primary" disabled={uploading} onClick={() => fileInput.current?.click()}>Choose files</button>
            </div>

            {workflowError && <p className="small error" role="alert">{workflowError}</p>}
            <WallDocuments projectId={id} files={files} workflows={workflows} onRefresh={loadWorkflow} onDelete={removeFile}
              onReplace={(f) => { replacing.current = f; replaceInput.current?.click(); }} />
            <input ref={replaceInput} type="file" accept="application/pdf,.pdf" hidden onChange={(e) => void replaceFile(e.target.files)} />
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
                  {shown.map((s) => {
                    const sheetType = pageKinds.get(s.id) || s.sheet_type;
                    return (
                      <Link key={s.id} href={`/projects/${id}/sheets/${s.id}`} className="sheet-card">
                        <Thumb sheet={s} />
                        <div className="meta">
                          <div className="num-title">
                            <strong>{s.number}</strong>
                            <span className="spacer" />
                            {sheetType === "floor_plan" && scaleBadge(s)}
                          </div>
                          <div className="small muted condensed" style={{ minHeight: 19, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {s.title || "Untitled"}
                          </div>
                          {(sheetType || s.walls_complete) && (
                            <div className="row" style={{ gap: 4 }}>
                              {sheetType && <span className="badge">{sheetTypeLabel(sheetType)}</span>}
                              {s.walls_complete && <span className="badge ok">Walls done</span>}
                            </div>
                          )}
                        </div>
                      </Link>
                    );
                  })}
                </div>
                {!shown.length && <div className="empty"><p style={{ margin: 0 }}>No sheets match.</p></div>}
              </>
            )}
          </>
        )}

        {tab === "team" && <TeamPanel projectId={id} />}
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
