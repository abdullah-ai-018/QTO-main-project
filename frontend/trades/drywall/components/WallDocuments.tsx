"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { sheetHref } from "@/lib/routes";
import { sheetTypeLabel } from "@/lib/format";
import type { OcrState, PlanFile } from "@/lib/types";
import { useProcessing } from "@/components/project/ProcessingPopup";

export interface WallPageStatus {
  sheet_id: string;
  page_number: number;
  kind: string | null;
  has_wall_types: boolean;
  stage: string;
  error: string | null;
  warning?: string | null;
  ocr?: OcrState | null;
}

interface ExtractedWallType {
  tag: string;
  color: string;
  description?: string | null;
  material?: string | null;
  thickness?: string | null;
  assembly?: string | null;
  evidence?: { text?: string } | null;
  requires_review?: boolean;
  page_number: number;
  sheet_id: string;
}

export interface WallDocumentStatus {
  file_id: string;
  stage: string;
  status: "idle" | "rendering" | "queued" | "running" | "failed" | "done";
  error: string | null;
  page_count: number;
  pages_done: number;
  pages: WallPageStatus[];
  wall_types: ExtractedWallType[];
  unsearched_plans?: number; // floor plans the tag search missed
}

const STAGE: Record<string, string> = {
  pdf_upload: "PDF upload",
  ocr: "Reading pages without text (OCR)",
  page_classification: "Page classification",
  wall_information: "Wall information extraction",
  wall_identification: "Wall identification",
  scale_verification: "Scale verification",
  red_detection: "Red detection",
  gemini_annotation: "Gemini annotation",
  claude_verification: "Claude verification",
  estimator_review: "Estimator review",
  final_results: "Final wall results",
  ready: "Ready",
};

function stageLabel(stage: string) {
  return STAGE[stage] || stage.replaceAll("_", " ");
}

/** The last OCR result of a page, in plain words: "could not read" or "timed out" with the reason, the status otherwise. */
function ocrText(ocr: OcrState) {
  if (ocr.status === "could not read" || ocr.status === "timed out") return `${ocr.status}${ocr.reason ? `: ${ocr.reason}` : ""}`;
  return ocr.status ?? "not read yet";
}

export default function WallDocuments({ projectId, files, workflows, onRefresh, onDelete, onReplace }: {
  projectId: string;
  files: PlanFile[];
  workflows: WallDocumentStatus[];
  onRefresh: () => Promise<unknown>;
  onDelete: (file: PlanFile) => Promise<void>;
  onReplace: (file: PlanFile) => void;
}) {
  const [submitting, setSubmitting] = useState<string[]>([]);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const processing = useProcessing(); // the same step list as the popup
  const byFile = new Map(workflows.map((workflow) => [workflow.file_id, workflow]));

  // While an OCR retry is queued or running, the page list is refreshed until the worker has written its result.
  const ocrPending = workflows.some((workflow) => workflow.pages.some((page) => page.ocr?.pending));
  const refresh = useRef(onRefresh);
  refresh.current = onRefresh;
  useEffect(() => {
    if (!ocrPending) return;
    const timer = window.setInterval(() => void refresh.current(), 3000);
    return () => window.clearInterval(timer);
  }, [ocrPending]);

  async function retryOcr(sheetId: string) {
    const key = `ocr:${sheetId}`;
    setSubmitting((list) => [...list, key]);
    setErrors((current) => ({ ...current, [key]: "" }));
    try {
      await api(`/sheets/${sheetId}/ocr/retry`, { method: "POST" });
      await onRefresh();
    } catch (error) {
      setErrors((current) => ({ ...current, [key]: (error as Error).message }));
    } finally {
      setSubmitting((list) => list.filter((id) => id !== key));
    }
  }

  async function start(fileId: string) {
    setSubmitting((files) => [...files, fileId]);
    setErrors((errors) => ({ ...errors, [fileId]: "" }));
    try {
      await api(`/files/${fileId}/wall-workflow`, { method: "POST" });
      await onRefresh();
    } catch (error) {
      setErrors((errors) => ({ ...errors, [fileId]: (error as Error).message }));
    } finally {
      setSubmitting((files) => files.filter((id) => id !== fileId));
    }
  }

  if (!files.length) return null;
  return (
    <div className="stack" style={{ gap: 10, marginBottom: 20 }}>
      {files.map((file) => {
        const workflow = byFile.get(file.id);
        const analyzing = file.status === "ready" && (workflow?.status === "running" || workflow?.status === "queued");
        const busy = submitting.includes(file.id);
        const pendingPdf = file.status === "uploaded" || file.status === "processing";
        const errorsForFile = errors[file.id] || workflow?.error || file.error;
        const missedPlans = workflow?.status === "done" && !!workflow.unsearched_plans;
        const canStart = file.status === "ready" && workflow &&
          (workflow.status === "idle" || workflow.status === "failed" || missedPlans);
        const classifiedPages = workflow?.pages.filter((page) => page.kind).length ?? 0;
        const extractedPages = workflow?.pages.filter((page) => page.has_wall_types && page.stage === "ready").length ?? 0;
        const informationPages = workflow?.pages.filter((page) => page.has_wall_types).length ?? 0;
        const pagesWithWarnings = workflow?.pages.filter((page) => page.warning).length ?? 0;
        return (
          <section key={file.id} className="panel" aria-label={file.filename}>
            <div className="panel-head" style={{ flexWrap: "wrap", borderBottom: errorsForFile || workflow?.pages.length ? undefined : 0 }}>
              <strong style={{ overflowWrap: "anywhere" }}>{file.filename}</strong>
              <span className="spacer" />
              <span className="small muted" role="status">
                {pendingPdf && (processing && !processing.done
                  ? processing.now
                  : `Rendering PDF pages ${file.pages_done}${file.page_count ? ` of ${file.page_count}` : ""}`)}
                {file.status === "failed" && "PDF rendering failed"}
                {file.status === "ready" && !workflow && `${file.page_count} pages ready`}
                {file.status === "ready" && workflow?.status === "idle" && "Page classification pending"}
                {file.status === "ready" && workflow?.status === "failed" && `${stageLabel(workflow.stage)} failed`}
                {analyzing && (workflow.stage === "wall_information"
                  ? `Extracting wall information · ${extractedPages} of ${informationPages} pages`
                  : `Classifying pages · ${classifiedPages} of ${workflow.page_count}`)}
                {workflow?.status === "done" && (workflow.wall_types.length ? "Wall information extracted" : "No wall types found")}
              </span>
              {pagesWithWarnings > 0 && (
                <span className="badge warn">{pagesWithWarnings} {pagesWithWarnings === 1 ? "page" : "pages"} to review</span>
              )}
              {canStart && (
                <button className="primary" disabled={busy} onClick={() => start(file.id)}>
                  {busy ? "Starting…" : workflow.status === "failed" ? "Retry analysis" : missedPlans ? "Retry wall tags" : "Analyze wall information"}
                </button>
              )}
              <button className="ghost small" onClick={() => onReplace(file)} title="Upload a corrected PDF in place of this one">Replace PDF</button>
              <button className="ghost danger small" onClick={() => void onDelete(file).catch((error: Error) => {
                setErrors((errors) => ({ ...errors, [file.id]: error.message }));
              })}>Delete</button>
            </div>
            {file.replaces_id && file.status !== "ready" && (() => {
              const old = files.find((other) => other.id === file.replaces_id);
              return old ? (
                <p className="small muted" style={{ margin: 0, padding: "8px 16px" }}>
                  {file.status === "failed"
                    ? `This PDF could not be read, so "${old.filename}" is still in use.`
                    : `Replaces "${old.filename}" when it is ready. Until then "${old.filename}" stays in use.`}
                </p>
              ) : null;
            })()}
            {errorsForFile && (
              <p className="small error" role="alert" style={{ margin: 0, padding: "10px 16px" }}>{errorsForFile}</p>
            )}
            {!!workflow?.pages.length && (
              <details style={{ padding: "10px 16px" }}>
                <summary className="small">Page classification and wall types</summary>
                {(() => {
                  // OCR runs one page at a time: say how many are queued, or how many were stopped and can be retried.
                  const queued = workflow.pages.filter((page) => page.ocr?.pending).length;
                  const timedOut = workflow.pages.filter((page) => page.ocr?.status === "timed out" && !page.ocr?.pending).length;
                  if (queued > 0) {
                    return <p className="small muted" style={{ margin: "8px 0 0" }}>OCR is running on {queued} page{queued === 1 ? "" : "s"}, one at a time</p>;
                  }
                  if (timedOut > 0) {
                    return <p className="small muted" style={{ margin: "8px 0 0" }}>OCR finished; {timedOut} page{timedOut === 1 ? "" : "s"} timed out, retry {timedOut === 1 ? "it" : "them"} one by one</p>;
                  }
                  return null;
                })()}
                <div className="table-wrap" style={{ marginTop: 8 }}>
                  <table className="list small">
                    <thead><tr><th>PDF page</th><th>Page classification</th><th>Status</th><th>OCR</th></tr></thead>
                    <tbody>
                      {workflow.pages.map((page) => {
                        const key = `ocr:${page.sheet_id}`;
                        const ocrBusy = !!page.ocr?.pending || submitting.includes(key);
                        return (
                          <tr key={page.sheet_id}>
                            <td><Link href={sheetHref(projectId, page.sheet_id, "drywall")}>Page {page.page_number}</Link></td>
                            <td>{page.kind ? sheetTypeLabel(page.kind) : "Pending"}</td>
                            <td>
                              {page.error || (page.has_wall_types && page.stage === "ready" ? "Wall information checked" : stageLabel(page.stage))}
                              {page.warning && <div className="xs warn">{page.warning}</div>}
                            </td>
                            <td>
                              {page.ocr ? (
                                <>
                                  <span className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                                    {ocrBusy && <span className="po-mini" aria-hidden="true" />}
                                    <span>{ocrBusy ? "Reading again…" : ocrText(page.ocr)}</span>
                                    <button className="ghost small" disabled={ocrBusy} onClick={() => void retryOcr(page.sheet_id)}>
                                      Retry OCR
                                    </button>
                                  </span>
                                  {page.ocr.seconds != null && !ocrBusy && (
                                    <div className="xs muted">
                                      {page.ocr.seconds} s{page.ocr.engine ? ` · ${page.ocr.engine}` : ""}
                                    </div>
                                  )}
                                </>
                              ) : (
                                <span className="muted">No OCR</span>
                              )}
                              {errors[key] && <div className="xs error" role="alert">{errors[key]}</div>}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                {!!workflow.wall_types.length && (
                  <div className="table-wrap" style={{ marginTop: 12 }}>
                    <table className="list small">
                      <thead><tr><th>Wall tag</th><th>Printed wall information</th><th>Source</th></tr></thead>
                      <tbody>
                        {workflow.wall_types.map((wallType, index) => (
                          <tr key={`${wallType.sheet_id}-${wallType.tag}-${index}`}>
                            <td>
                              <span className="row" style={{ gap: 6 }}>
                                <span className="swatch" style={{ background: wallType.color }} aria-hidden="true" />
                                <strong>{wallType.tag}</strong>
                                {wallType.requires_review && <span className="badge warn">Review</span>}
                              </span>
                            </td>
                            <td>
                              {[wallType.description, wallType.thickness, wallType.material, wallType.assembly]
                                .filter(Boolean).join(" · ") || "Tag only"}
                              {wallType.evidence?.text && wallType.evidence.text !== wallType.description && (
                                <div className="muted xs">{wallType.evidence.text}</div>
                              )}
                            </td>
                            <td><Link href={sheetHref(projectId, wallType.sheet_id, "drywall")}>Page {wallType.page_number}</Link></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </details>
            )}
          </section>
        );
      })}
    </div>
  );
}

