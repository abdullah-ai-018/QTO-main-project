"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ConditionsTable from "@/components/project/ConditionsTable";
import DashIcon from "@/components/dashboard/Icons";
import Icon from "@/components/layout/Icon";
import SummaryTable from "@/components/project/SummaryTable";
import AppShell from "@/components/layout/AppShell";
import ProcessingPopup, { GatedLink, ProcessingGateLine } from "@/components/project/ProcessingPopup";
import TrainingData from "@/components/project/TrainingData";
import WallDocuments, { type WallDocumentStatus } from "@/components/project/WallDocuments";
import { api, API_URL } from "@/lib/api";
import { dueText, sheetTypeLabel, STATUS } from "@/lib/format";
import type { PlanFile, Project, Sheet } from "@/lib/types";

type Tab = "sheets" | "conditions" | "summary";
type SheetFilter = "all" | "plans" | "ceilings" | "other";

/** A page's picture, fetched when it is about to be seen: a long set opens at once instead of loading every page first. */
function Thumb({ sheet }: { sheet: Sheet }) {
  return <img className="thumb" src={`${API_URL}/sheets/${sheet.id}/thumbnail`} loading="lazy" decoding="async"
    alt={`${sheet.number} thumbnail`} />;
}

export default function ProjectPage() {
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [files, setFiles] = useState<PlanFile[]>([]);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadedHere, setUploadedHere] = useState(false);
  const [error, setError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  const replaceInput = useRef<HTMLInputElement>(null);
  const replacing = useRef<PlanFile | null>(null);
  const [wantUpload, setWantUpload] = useState(false);
  const [uploadedHere, setUploadedHere] = useState(false); // this person started the upload, so they wait behind the popup
  // The dashboard's new-project card uploads first and then opens the project here: the popup shows, as for an upload.
  useEffect(() => { if (new URLSearchParams(window.location.search).get("uploaded") === "1") setUploadedHere(true); }, []);
  // The plan viewer links straight to the wall types (?tab=conditions) and to the bill of quantities (?tab=summary).
  useEffect(() => {
    const asked = new URLSearchParams(window.location.search).get("tab");
    if (asked === "conditions" || asked === "summary") setTab(asked);
  }, []);

  const loadProjectSheets = useCallback(async () => {
    const [nextProject, nextFiles, nextSheets] = await Promise.all([
      api<Project>(`/projects/${id}`),
      api<PlanFile[]>(`/projects/${id}/files`),
      api<Sheet[]>(`/projects/${id}/sheets`),
    ]);
    setProject(nextProject);
    setFiles(nextFiles);
    setSheets(nextSheets);
    setLoaded(true);
  }, [id]);

  useEffect(() => {
    api<Project>(`/projects/${id}`).then(setProject).catch((e) => setError(e.message));
    loadSheets().catch((e) => setError(e.message));
  }, [id, loadSheets]);

  const processing = files.some((file) => file.status === "uploaded" || file.status === "processing");
  useEffect(() => {
    if (!processing) return;
    const timer = window.setInterval(() => {
      loadProjectSheets().catch(() => {});
    }, 2500);
    return () => window.clearInterval(timer);
  }, [processing, loadProjectSheets]);

  useEffect(() => {
    if (!fileStates) return;
    loadWorkflow().catch((e: Error) => setWorkflowError(e.message));
  }, [fileStates, loadWorkflow]);

  async function uploadPdf(list: FileList | null) {
    const file = list?.[0];
    if (fileInput.current) fileInput.current.value = "";
    if (!file) return;
    if (file.type !== "application/pdf" && !file.name.toLowerCase().endsWith(".pdf")) {
      setError("Choose a PDF drawing set.");
      return;
    }
    setError("");
    setUploading(true);
    setUploadedHere(true);
    try {
      const notes: string[] = [];
      for (const file of pdfs) {
        const form = new FormData();
        form.append("file", file);
        notes.push(restoredNote(await api<PlanFile>(`/projects/${id}/files`, { form })));
      }
      setInfo(notes.filter(Boolean).join(" "));
      await loadSheets();
    } catch (e) {
      setError((e as Error).message);
      await loadSheets().catch(() => {});
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  // Opened from the viewer's "Upload PDF": show the upload area.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("upload") === "1") setWantUpload(true);
  }, []);

  /** A PDF went wrong: upload the corrected one. The old one stays in use until the new one is ready, then it is
   * hidden (kept, not deleted). If the new one fails, the old one is simply kept. */
  async function replaceFile(list: FileList | null) {
    const old = replacing.current;
    const file = list?.[0];
    if (replaceInput.current) replaceInput.current.value = "";
    if (!old || !file) return;
    if (!confirm(`Replace "${old.filename}" with "${file.name}"? The old PDF stays in use until the new one is ready, then it is hidden. Nothing is deleted.`)) return;
    setError("");
    setUploading(true);
    setUploadedHere(true);
    try {
      const form = new FormData();
      form.append("file", file);
      setInfo(restoredNote(await api<PlanFile>(`/projects/${id}/files?replaces=${encodeURIComponent(old.id)}`, { form })));
      await loadSheets();
    } catch (e) {
      setError((e as Error).message);
      await loadSheets().catch(() => {});
    } finally {
      setUploading(false);
    }
  }

  const dashboardHref = sheets[0] ? `/projects/${id}/sheets/${sheets[0].id}` : null;

  return (
    <AppShell>
      <ProcessingPopup projectId={id} uploading={uploading} modal={uploadedHere}>
      <main className={`page pj-page pj-proj ${over ? "over" : ""}`}
        onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setOver(true); } }}
        onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOver(false); }}
        onDrop={(e) => { e.preventDefault(); setOver(false); upload(e.dataTransfer.files); }}>
        <div className="pj-scene" aria-hidden="true" />
        <div className="crumbs"><Link href="/projects">← Projects</Link></div>
        {project && (
          <div className="pj-title">
            <span className="pj-folder" aria-hidden="true"><DashIcon name="projects" size={22} /></span>
            <div>
              <span className="cl-sheet-home-eyebrow">PROJECT SHEETS</span>
              <h1>{project?.name || (loaded ? "Your sheets" : "Loading project…")}</h1>
              <p>{sheets.length ? "Choose a sheet to open your takeoff dashboard." : "Your uploaded drawing sheets will appear here."}</p>
            </div>
            {dashboardHref && <Link className="cl-sheet-home-dashboard" href={dashboardHref}>Dashboard <span aria-hidden="true">→</span></Link>}
          </header>

          <input ref={fileInput} type="file" accept="application/pdf,.pdf" hidden onChange={(event) => void uploadPdf(event.target.files)} />
          {error && <div className="error" role="alert">{error}</div>}

          {!loaded ? (
            <div className="cl-sheet-home-state" role="status">Loading your sheets…</div>
          ) : sheets.length ? (
            <section className="cl-sheet-home-grid" aria-label="Your sheets">
              {sheets.map((sheet) => (
                <GatedLink key={sheet.id} href={`/projects/${id}/sheets/${sheet.id}`} className="cl-sheet-home-card">
                  <SheetPreview sheet={sheet} />
                  <div className="cl-sheet-home-card-info">
                    <span className="cl-sheet-home-number">{sheet.number || `Page ${sheet.page_index + 1}`}</span>
                    <strong>{sheet.title || "Untitled sheet"}</strong>
                    <span className="cl-sheet-home-type">{sheet.sheet_type ? sheetTypeLabel(sheet.sheet_type) : "Drawing sheet"}</span>
                    <span className="cl-sheet-home-card-action">Dashboard <span aria-hidden="true">→</span></span>
                  </div>
                </GatedLink>
              ))}
            </section>
          ) : files.length ? (
            <div className="cl-sheet-home-state" role="status">
              <strong>{files.some((file) => file.status === "failed") ? "This drawing set needs attention" : "Preparing your sheets"}</strong>
              <span>{files.some((file) => file.status === "failed") ? "The uploaded PDF could not be processed. Replace it to continue." : "Your uploaded PDF is being processed. Your sheets will appear here when they are ready."}</span>
            </div>
          ) : (
            <div className="cl-sheet-home-state">
              <strong>No sheets yet</strong>
              <span>Upload a PDF drawing set to get started.</span>
              <button type="button" className="cl-sheet-home-dashboard" disabled={uploading} onClick={() => fileInput.current?.click()}>
                {uploading ? "Uploading…" : "Upload PDF"}
              </button>
            </div>
          </div>
        )}
        <input ref={fileInput} type="file" accept="application/pdf,.pdf" multiple hidden onChange={(e) => upload(e.target.files)} />

        <div className="tabs" role="tablist">
          {([["sheets", "Sheets"], ["conditions", "Wall types & conditions"], ["summary", "Quantities & export"]] as [Tab, string][]).map(([t, label]) => (
            <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>
              {label}{t === "sheets" && <span className="count">{sheets.length}</span>}
            </button>
          ))}
        </div>
        {error && <div className="error" role="alert">{error}</div>}
        {info && <div className="notice-ok" role="status">{info}<button className="ghost small" onClick={() => setInfo("")} aria-label="Close">×</button></div>}

        {tab === "sheets" && (
          <>
            {workflowError && <p className="small error" role="alert">{workflowError}</p>}
            <WallDocuments projectId={id} files={files} workflows={workflows} onRefresh={loadWorkflow} onDelete={removeFile}
              onReplace={(f) => { replacing.current = f; replaceInput.current?.click(); }} />
            <input ref={replaceInput} type="file" accept="application/pdf,.pdf" hidden onChange={(e) => void replaceFile(e.target.files)} />

            {sheets.length === 0 ? (
              !files.length && (
                <div className="empty">
                  <h3>No sheets yet</h3>
                  <p>Upload the architectural set to start measuring.</p>
                  <button className="primary" disabled={uploading} onClick={() => fileInput.current?.click()}>Upload PDF</button>
                  <p className="xs pj-vector" style={{ marginTop: 8 }}>Vector PDFs only</p>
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
                <ProcessingGateLine />
                <div className="grid pj-sheets">
                  {shown.map((s, index) => {
                    const sheetType = pageKinds.get(s.id) || s.sheet_type;
                    return (
                      <GatedLink key={s.id} href={`/projects/${id}/sheets/${s.id}`} className="sheet-card"
                        delay={Math.min(index, 20) * 35}>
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
                      </GatedLink>
                    );
                  })}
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
      </ProcessingPopup>
    </AppShell>
  );
}
