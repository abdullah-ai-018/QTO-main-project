"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import AppShell from "@/components/layout/AppShell";
import ProcessingPopup, { GatedLink } from "@/components/project/ProcessingPopup";
import { api, useAuthedImage, useRequireAuth } from "@/lib/api";
import { sheetTypeLabel } from "@/lib/format";
import type { PlanFile, Project, Sheet } from "@/lib/types";

function SheetPreview({ sheet }: { sheet: Sheet }) {
  const [near, setNear] = useState(false);
  const holder = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = holder.current;
    if (!el || near) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) setNear(true);
    }, { rootMargin: "300px" });
    observer.observe(el);
    return () => observer.disconnect();
  }, [near]);
  const url = useAuthedImage(near ? `/sheets/${sheet.id}/thumbnail` : null);
  return url
    ? <img className="cl-sheet-home-thumb" src={url} alt={`${sheet.number || `Page ${sheet.page_index + 1}`} preview`} />
    : <div ref={holder} className="cl-sheet-home-thumb cl-sheet-home-loading" aria-label="Loading sheet preview" />;
}

export default function ProjectPage() {
  const ready = useRequireAuth();
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [files, setFiles] = useState<PlanFile[]>([]);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadedHere, setUploadedHere] = useState(false);
  const [error, setError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);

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
    if (!ready) return;
    loadProjectSheets().catch((err: Error) => {
      setError(err.message);
      setLoaded(true);
    });
  }, [ready, loadProjectSheets]);

  const processing = files.some((file) => file.status === "uploaded" || file.status === "processing");
  useEffect(() => {
    if (!processing) return;
    const timer = window.setInterval(() => {
      loadProjectSheets().catch(() => {});
    }, 2500);
    return () => window.clearInterval(timer);
  }, [processing, loadProjectSheets]);

  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("uploaded") === "1") setUploadedHere(true);
  }, []);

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
      const form = new FormData();
      form.append("file", file);
      await api<PlanFile>(`/projects/${id}/files`, { form });
      await loadProjectSheets();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setUploading(false);
    }
  }

  const dashboardHref = sheets[0] ? `/projects/${id}/sheets/${sheets[0].id}` : null;

  return (
    <AppShell>
      <ProcessingPopup projectId={id} uploading={uploading} modal={uploadedHere}
        onDone={(done) => { if (done) void loadProjectSheets(); }}>
        <main className="page pj-page pj-proj cl-sheet-home">
          <header className="cl-sheet-home-header">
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
          )}
        </main>
      </ProcessingPopup>
    </AppShell>
  );
}
