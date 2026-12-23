"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ConditionsTable from "@/trades/drywall/components/ConditionsTable";
import DashIcon from "@/components/dashboard/Icons";
import Icon from "@/components/layout/Icon";
import SummaryTable from "@/components/project/SummaryTable";
import AppShell from "@/components/layout/AppShell";
import TradeSwitcher from "@/components/layout/TradeSwitcher";
import ProcessingPopup, { GatedLink, ProcessingGateLine } from "@/components/project/ProcessingPopup";
import TrainingData from "@/trades/drywall/components/TrainingData";
import WallDocuments, { type WallDocumentStatus } from "@/trades/drywall/components/WallDocuments";
import { api, API_URL } from "@/lib/api";
import { rememberTrade, sheetHref } from "@/lib/routes";
import { useJobTrade } from "@/lib/trades";
import TradeExport from "@/components/project/TradeExport";
import ProjectTrades from "@/components/project/ProjectTrades";
import { dueText, sheetTypeLabel, STATUS } from "@/lib/format";
import type { IdentifiedTradeSheet, PlanFile, ProcessingGate, Project, Sheet } from "@/lib/types";

type Tab = "sheets" | "conditions" | "summary";

/** A page's picture, fetched when it is about to be seen: a long set opens at once instead of loading every page first. */
function Thumb({ sheet }: { sheet: Sheet }) {
  return <img className="thumb" src={`${API_URL}/sheets/${sheet.id}/thumbnail`} loading="lazy" decoding="async"
    alt={`${sheet.number} thumbnail`} />;
}

function verificationBadge(s: Sheet) {
  if (s.scale_verified && s.pixels_per_foot) {
    return (
      <span className="badge ok" title={`Verified scale: ${s.scale_text || `${s.pixels_per_foot.toFixed(1)} px/ft`}`}>
        ✓ Verified
      </span>
    );
  }
  if (s.pixels_per_foot) {
    return (
      <span className="badge warn" title="Scale detected from drawing — verify before measuring">
        Detected
      </span>
    );
  }
  return <span className="badge" title="No scale set — calibrate inside Takeoff Studio">No scale</span>;
}

type SheetFilter = "all" | "valid" | "verified" | "detected" | "no_scale" | "other";

const VALID_TYPES_BY_TRADE: Record<string, Set<string>> = {
  drywall: new Set(["floor_plan", "reflected_ceiling_plan", "wall_schedule"]),
  flooring: new Set(["floor_plan", "finish_schedule"]),
  roofing: new Set([
    "Roof Plan", "Roof Framing Plan", "Roof Demolition Plan", "Roof Assembly Schedule",
    "Roof Detail", "Building Section", "Building Elevation", "Roof Drainage Plan", "Roofing Specification",
  ]),
};

export default function ProjectPage() {
  const { id } = useParams<{ id: string }>();
  const [tradesKey, setTradesKey] = useState(0);        // bumped when the job's trades are edited
  const [editingTrades, setEditingTrades] = useState(false);
  // A job is worked in the trades it was bid on, never just the last trade used on some other job.
  const { trade, trades: projectTrades, loading: tradesLoading, error: tradesError } = useJobTrade(id, tradesKey);
  const tradesReady = !tradesLoading || projectTrades.length > 0; // no links are offered until the trade is known
  const drywall = trade === "drywall";
  const tradeInfo = projectTrades.find((t) => t.key === trade) || null;
  const [project, setProject] = useState<Project | null>(null);
  const [files, setFiles] = useState<PlanFile[]>([]);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [processingGate, setProcessingGate] = useState<ProcessingGate | null>(null);
  const [workflows, setWorkflows] = useState<WallDocumentStatus[]>([]);
  const [workflowError, setWorkflowError] = useState("");
  const [tab, setTab] = useState<Tab>("sheets");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");
  const [uploading, setUploading] = useState(false);
  const [over, setOver] = useState(false);
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<SheetFilter>("all");
  const [verifyingId, setVerifyingId] = useState<string | null>(null);
  const [retryingTrade, setRetryingTrade] = useState(false);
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

  const loadSheets = useCallback(async () => {
    const [f, s, pg] = await Promise.all([
      api<PlanFile[]>(`/projects/${id}/files`),
      api<Sheet[]>(`/projects/${id}/sheets`),
      api<ProcessingGate>(`/projects/${id}/processing`).catch(() => null),
    ]);
    setFiles(f);
    setSheets(s);
    if (pg) setProcessingGate(pg);
    return f;
  }, [id]);

  const loadWorkflow = useCallback(async () => {
    const result = await api<{ files: WallDocumentStatus[] }>(`/projects/${id}/wall-workflow`);
    setWorkflows(result.files);
    setWorkflowError("");
  }, [id]);

  useEffect(() => {
    api<Project>(`/projects/${id}`).then(setProject).catch((e) => setError(e.message));
    loadSheets().catch((e) => setError(e.message));
  }, [id, loadSheets]);

  // Poll while any file is still being processed.
  const busy = files.some((f) => f.status === "uploaded" || f.status === "processing");
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(() => loadSheets().catch(() => {}), 2000);
    return () => clearInterval(t);
  }, [busy, loadSheets]);

  const fileStates = files.map((f) => `${f.id}:${f.status}`).join(",");
  useEffect(() => {
    if (!fileStates || !drywall) {
      if (!drywall) setWorkflows([]);
      return;
    }
    loadWorkflow().catch((e: Error) => setWorkflowError(e.message));
  }, [fileStates, drywall, loadWorkflow]);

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
      replacing.current = null;
    }
  }

  async function removeFile(f: PlanFile) {
    if (!confirm(`Remove "${f.filename}" from this project? Its sheets and takeoff are kept: uploading the same PDF again brings everything back.`)) return;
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

  async function verifySheetScale(s: Sheet) {
    if (!s.pixels_per_foot) return;
    setVerifyingId(s.id);
    setError("");
    try {
      const updated = await api<Sheet>(`/sheets/${s.id}`, {
        method: "PATCH",
        body: { scale_verified: true, scale_text: s.scale_text || undefined },
      });
      setSheets((prev) => prev.map((row) => (row.id === updated.id ? { ...row, ...updated } : row)));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setVerifyingId(null);
    }
  }

  async function retryTradeProcessing() {
    setRetryingTrade(true);
    setError("");
    try {
      await api(`/projects/${id}/processing/retry?trade=${encodeURIComponent(trade)}`, { method: "POST" });
      await loadSheets();
      setInfo(`${tradeInfo?.label || trade} analysis started. Updating sheet verification and classifications…`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setRetryingTrade(false);
    }
  }

  const pageKinds = useMemo(
    () => (drywall ? new Map(workflows.flatMap((workflow) => workflow.pages).filter((p) => p.kind).map((p) => [p.sheet_id, p.kind])) : new Map<string, string>()),
    [drywall, workflows],
  );
  const tradeIdentified = useMemo(() => {
    const active = (processingGate?.trades || []).find((t) => t.trade === trade);
    const map = new Map<string, IdentifiedTradeSheet>();
    for (const sh of active?.identified_sheets || []) map.set(sh.sheet_id, sh);
    return map;
  }, [processingGate, trade]);
  const isSheetValid = useCallback((s: Sheet) => {
    if (tradeIdentified.has(s.id)) return true;
    const sheetType = (drywall ? pageKinds.get(s.id) : undefined) || s.sheet_type;
    return Boolean(sheetType && VALID_TYPES_BY_TRADE[trade]?.has(sheetType));
  }, [tradeIdentified, drywall, pageKinds, trade]);
  const counts = useMemo(() => {
    const c = { all: sheets.length, valid: 0, verified: 0, detected: 0, no_scale: 0, other: 0 };
    sheets.forEach((s) => {
      const valid = isSheetValid(s);
      if (valid) c.valid += 1;
      else c.other += 1;
      if (s.scale_verified && s.pixels_per_foot) c.verified += 1;
      else if (s.pixels_per_foot) c.detected += 1;
      else c.no_scale += 1;
    });
    return c;
  }, [sheets, isSheetValid]);
  const shown = sheets.filter((s) => {
    if (q.trim() && !`${s.number} ${s.title}`.toLowerCase().includes(q.trim().toLowerCase())) return false;
    if (filter === "valid") return isSheetValid(s);
    if (filter === "other") return !isSheetValid(s);
    if (filter === "verified") return Boolean(s.scale_verified && s.pixels_per_foot);
    if (filter === "detected") return Boolean(!s.scale_verified && s.pixels_per_foot);
    if (filter === "no_scale") return !s.pixels_per_foot;
    return true;
  });
  const activeTradeSummary = (processingGate?.trades || []).find((t) => t.trade === trade);
  const view: Tab = !drywall && tab === "conditions" ? "sheets" : tab; // drywall's tab is gone for other trades
  const due = dueText(project?.bid_due_date || null);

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
              <h1>{project.name}</h1>
              <div className="pj-meta">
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
            <div className="pj-acts">
              <TradeSwitcher trades={projectTrades} current={trade} onEdit={() => setEditingTrades(true)}
                onPick={(key) => rememberTrade(key)} />
              <button className={`primary ${wantUpload ? "wanted" : ""}`} disabled={uploading} title="Vector PDFs only. You can also drop a PDF anywhere on this page."
                onClick={() => fileInput.current?.click()}>
                <Icon name="upload" size={15} /> {uploading ? "Uploading…" : "Add PDF"}
              </button>
              <select value={project.status} onChange={(e) => setStatus(e.target.value)} aria-label="Project status">
                {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
              </select>
              <button className="ghost danger" onClick={removeProject}><Icon name="trash" size={15} /> Delete</button>
            </div>
          </div>
        )}
        <input ref={fileInput} type="file" accept="application/pdf,.pdf" multiple hidden onChange={(e) => upload(e.target.files)} />

        {editingTrades && project && (
          <ProjectTrades projectId={id} current={project.trades || []} onClose={() => setEditingTrades(false)}
            onSaved={(trades) => { setProject({ ...project, trades }); setTradesKey((n) => n + 1); }} />
        )}

        <div className="tabs" role="tablist">
          {([["sheets", "Sheets"], ...(drywall ? [["conditions", "Wall types & conditions"]] : []),
            ["summary", "Quantities & export"]] as [Tab, string][]).map(([t, label]) => (
            <button key={t} role="tab" aria-selected={view === t} className={view === t ? "active" : ""} onClick={() => setTab(t)}>
              {label}{t === "sheets" && <span className="count">{sheets.length}</span>}
            </button>
          ))}
        </div>
        {error && <div className="error" role="alert">{error}</div>}
        {tradesError && <div className="error" role="alert">{tradesError} Reload the page to try again.</div>}
        {info && <div className="notice-ok" role="status">{info}<button className="ghost small" onClick={() => setInfo("")} aria-label="Close">×</button></div>}

        {view === "sheets" && (
          <>
            {workflowError && <p className="small error" role="alert">{workflowError}</p>}
            {drywall && <WallDocuments projectId={id} files={files} workflows={workflows} onRefresh={loadWorkflow} onDelete={removeFile}
              onReplace={(f) => { replacing.current = f; replaceInput.current?.click(); }} />}
            {!drywall && files.map((f) => (
              <div key={f.id} className="row small" style={{ gap: 8, margin: "0 0 6px" }}>
                <Icon name="pdf" size={15} />
                <span>{f.filename}</span>
                <span className="spacer" />
                <button className="ghost small" onClick={() => { replacing.current = f; replaceInput.current?.click(); }}>Replace</button>
                <button className="ghost small danger" onClick={() => removeFile(f)}>Delete</button>
              </div>
            ))}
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
                    {([
                      ["all", "All"],
                      ["valid", `Valid (${tradeInfo?.label || trade})`],
                      ["verified", "Verified scale"],
                      ["detected", "Scale detected"],
                      ["no_scale", "No scale"],
                      ["other", "Other / Ref"],
                    ] as [SheetFilter, string][]).map(([k, label]) => (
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
                <div className="pj-scale-summary">
                  <div className="pj-scale-stats">
                    <span className="pj-stat-pill ok"><i />{counts.verified} Verified scale</span>
                    <span className="pj-stat-pill warn"><i />{counts.detected} Scale detected (awaiting confirm)</span>
                    <span className="pj-stat-pill none"><i />{counts.no_scale} No scale</span>
                  </div>
                  {counts.valid > 0 && (
                    <span>{counts.valid} {tradeInfo?.label || trade} sheet{counts.valid === 1 ? "" : "s"} identified</span>
                  )}
                </div>
                {activeTradeSummary && activeTradeSummary.status === "failed" && activeTradeSummary.can_retry ? (
                  <div className="pj-retry-row" role="alert">
                    <span>{activeTradeSummary.error || `${tradeInfo?.label || trade} processing did not complete.`}</span>
                    <button type="button" className="pj-retry-btn" disabled={retryingTrade} onClick={retryTradeProcessing}>
                      {retryingTrade ? "Starting…" : `Run ${tradeInfo?.label || trade} analysis`}
                    </button>
                  </div>
                ) : (
                  <ProcessingGateLine />
                )}
                <div className="grid pj-sheets">
                  {tradesReady && shown.map((s, index) => {
                    const identified = tradeIdentified.get(s.id);
                    const sheetType = identified?.category || (drywall ? pageKinds.get(s.id) : undefined) || s.sheet_type;
                    const validForTrade = isSheetValid(s);
                    const hasVerifiedScale = Boolean(s.scale_verified && s.pixels_per_foot);
                    const hasDetectedScale = Boolean(!s.scale_verified && s.pixels_per_foot);
                    const scaleLabel = s.scale_text || (s.pixels_per_foot ? `${s.pixels_per_foot.toFixed(1)} px/ft` : "Not set");
                    return (
                      <div key={s.id} className="sheet-card">
                        <GatedLink href={sheetHref(id, s.id, trade)} className="sheet-card-link" delay={Math.min(index, 20) * 35}>
                          <Thumb sheet={s} />
                          <div className="meta">
                            <div className="num-title" style={{ gap: 6 }}>
                              <strong>{s.number}</strong>
                              <span className="spacer" />
                              {verificationBadge(s)}
                            </div>
                            <div className="sheet-card-title" title={s.title || "Untitled"}>
                              {s.title || "Untitled"}
                            </div>
                            <div className="row" style={{ gap: 4, flexWrap: "wrap", marginTop: 2 }}>
                              {validForTrade ? (
                                <span className={`badge ${hasVerifiedScale ? "ok" : "info"}`}>
                                  Valid{sheetType ? ` · ${sheetTypeLabel(sheetType)}` : ""}
                                </span>
                              ) : (
                                <span className="badge" title={`Not identified as a primary ${tradeInfo?.label || trade} plan`}>
                                  {sheetType ? sheetTypeLabel(sheetType) : "Reference"} · Not {tradeInfo?.label || trade}
                                </span>
                              )}
                              {drywall && s.walls_complete && <span className="badge ok">Walls done</span>}
                            </div>
                          </div>
                        </GatedLink>
                        <div className={`pj-scale-box ${hasVerifiedScale ? "ok" : hasDetectedScale ? "warn" : "none"}`}>
                          <div className="pj-scale-readout" title={s.pixels_per_foot ? `${scaleLabel} (${s.pixels_per_foot.toFixed(2)} px/ft)` : "Scale not calibrated"}>
                            <span className="pj-scale-dot" aria-hidden="true" />
                            <span>Scale: {scaleLabel}</span>
                          </div>
                          {hasVerifiedScale && s.pixels_per_foot ? (
                            <span className="pj-scale-sub">{s.pixels_per_foot.toFixed(1)} px/ft</span>
                          ) : hasDetectedScale ? (
                            <button
                              type="button"
                              className="pj-verify-btn"
                              disabled={verifyingId === s.id}
                              onClick={() => void verifySheetScale(s)}
                              title={`Confirm printed scale ${scaleLabel}`}
                            >
                              {verifyingId === s.id ? "Saving…" : "Verify"}
                            </button>
                          ) : (
                            <span className="pj-scale-sub">Set in Studio</span>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
                {!shown.length && <div className="empty"><p style={{ margin: 0 }}>No sheets match.</p></div>}
              </>
            )}
          </>
        )}

        {view === "conditions" && <ConditionsTable projectId={id} />}
        {view === "summary" && project && (drywall ? (
          <>
            <SummaryTable project={project} onProjectChange={setProject} />
            <TrainingData projectId={id} />
          </>
        ) : tradeInfo && <TradeExport projectId={id} trade={tradeInfo} />)}
      </main>
      </ProcessingPopup>
    </AppShell>
  );
}

/** What to tell the estimator when an upload was a PDF the project already had. */
function restoredNote(file: PlanFile): string {
  if (file.restored === "restored") {
    return `"${file.filename}" was read here before, so its earlier work came back as it was`
      + `${file.restored_walls ? ` (${file.restored_walls} traced ${file.restored_walls === 1 ? "item" : "items"})` : ""}. Nothing was read again.`;
  }
  if (file.restored === "already_here") return `"${file.filename}" is already in this project, so it was not added twice.`;
  return "";
}
