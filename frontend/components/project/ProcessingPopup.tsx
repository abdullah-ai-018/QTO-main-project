"use client";

import Link from "next/link";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import type { PlanFile, ProcessingGate, ProcessingStep, ProcessingStepState } from "@/lib/types";
import type { WallDocumentStatus, WallPageStatus } from "./WallDocuments";

interface ContextDoc {
  document_id: string;
  status: string;
  saved_pages: number;
  ready_pages: number;
  page_count: number;
}

/** The text the owner asked for when everything is finished. */
export const DONE_TEXT = "Done. You can open the floor plans now.";
const UPLOAD = "Uploading";
const POLL_MS = 3000;

/** The order of the wall workflow stages, so a step can tell whether a PDF is before, in or after it. */
const STAGE_ORDER = ["pdf_upload", "ocr", "page_classification", "wall_information", "wall_identification", "scale_verification",
  "red_detection", "gemini_annotation", "claude_verification", "estimator_review", "final_results", "ready"];
const stageAt = (stage: string) => STAGE_ORDER.indexOf(stage);
const OCR_STAGE = stageAt("ocr");
const PAGE_CLASSIFICATION = stageAt("page_classification");
const WALL_INFORMATION = stageAt("wall_information");
const WALL_IDENTIFICATION = stageAt("wall_identification");
const FINAL_RESULTS = stageAt("final_results");
/** A workflow that has stopped for good, or waits for the estimator to verify the scale on a plan: its processing is finished. */
const SETTLED = new Set(["done", "waiting_scale"]);

interface ContextSnapshot {
  files: PlanFile[];
  workflows: WallDocumentStatus[];
  documents: ContextDoc[] | null;
}

/** What the status says about the processing: whether it is all done, and the steps to show. */
export interface Reading {
  done: boolean;
  steps: ProcessingStep[];
  /** True when the backend sent its own gate (the project endpoint or the files' processing_done). */
  backend: boolean;
}

/** The backend's step, with the label of its PDF when the project has more than one. */
function fromBackend(steps: ProcessingStep[], filename: string | null): ProcessingStep[] {
  return steps.map((s) => ({
    key: s.key,
    label: filename ? `${filename}: ${s.label}` : s.label,
    state: s.state,
    message: s.message || null,
  }));
}

/**
 * The one place that decides what the popup shows. The project gate (GET /projects/{id}/processing) is used when it is there.
 * Next come the files' own processing_done and processing_steps. Responses from an older backend have neither: then the same
 * steps are worked out here from the file status, the context and the wall workflow.
 */
export function readStatus(gate: ProcessingGate | null, snapshot: ContextSnapshot): Reading {
  if (gate && typeof gate.processing_done === "boolean" && Array.isArray(gate.files)) {
    const several = gate.files.length > 1;
    return {
      backend: true,
      done: gate.processing_done,
      steps: gate.files.flatMap((f) => fromBackend(f.steps ?? [], several ? f.filename : null)),
    };
  }
  const flagged = snapshot.files.filter((f) => typeof f.processing_done === "boolean");
  if (flagged.length) {
    const several = flagged.length > 1;
    return {
      backend: true,
      done: flagged.every((f) => f.processing_done === true),
      steps: flagged.flatMap((f) => fromBackend(f.processing_steps ?? [], several ? f.filename : null)),
    };
  }
  const steps = fallbackSteps(snapshot.files, snapshot.workflows, snapshot.documents);
  return { backend: false, done: steps.every((s) => s.state === "done" || s.state === "failed"), steps };
}

const step = (label: string, state: ProcessingStepState, message: string | null): ProcessingStep => ({ key: label, label, state, message });

function fallbackSteps(files: PlanFile[], workflows: WallDocumentStatus[], documents: ContextDoc[] | null): ProcessingStep[] {
  const live = files.filter((f) => f.status !== "failed");
  const rendering = files.filter((f) => f.status === "uploaded" || f.status === "processing");
  const failedFile = files.find((f) => f.status === "failed");
  const ready = files.filter((f) => f.status === "ready");
  const readyIds = new Set(ready.map((f) => f.id));
  const lists = workflows.filter((w) => readyIds.has(w.file_id));
  const missing = ready.length - lists.length; // ready PDFs whose wall analysis has not been started

  // Rendering the pages.
  const pages = live.reduce((sum, f) => sum + (f.page_count || 0), 0);
  const rendered = live.reduce((sum, f) => sum + (f.status === "ready" ? f.page_count || 0 : f.pages_done || 0), 0);
  const progress = pages ? `${rendered} of ${pages}` : null;
  const renderStep = rendering.length
    ? step("Rendering pages", "running", progress)
    : failedFile
      ? step("Rendering pages", "failed", failedFile.error || "This PDF could not be read")
      : step("Rendering pages", "done", progress);

  // Saving the text of every page (the chatbot's context).
  const docPages = documents?.reduce((sum, d) => sum + (d.page_count || 0), 0) ?? 0;
  const saved = documents?.reduce((sum, d) => sum + (d.saved_pages || 0), 0) ?? 0;
  const indexing = !!documents?.some((d) => d.status === "indexing");
  const contextStep = step(
    "Reading text and tables (context saved)",
    files.length === 0 ? "done" : indexing ? "running" : rendering.length ? "waiting" : "done",
    docPages ? `${saved} of ${docPages}` : null,
  );

  // The wall workflow: one step per group of stages. A failed workflow fails every step from its stage on.
  const wallStep = (label: string, lo: number, hi: number): ProcessingStep => {
    let running = false;
    let waiting = false;
    let failure: string | null = null;
    let idle = false;
    for (const w of lists) {
      const at = stageAt(w.stage);
      if (w.status === "failed") {
        if (at <= hi) failure = failure ?? w.error ?? "Stopped";
        continue;
      }
      if (at > hi || SETTLED.has(w.status)) continue;
      if ((w.status === "running" || w.status === "queued") && at >= lo) running = true;
      else waiting = true;
      if (w.status === "idle") idle = true;
    }
    if (failure !== null) return step(label, "failed", failure);
    if (running) return step(label, "running", null);
    if (waiting || missing > 0) {
      return step(label, "waiting", idle || missing > 0 ? "Start it with Analyze wall information" : null);
    }
    return step(label, "done", null);
  };

  // Reading the pages without text (OCR): one page at a time.
  const wallPages: WallPageStatus[] = lists.flatMap((w) => w.pages);
  const ocrPending = wallPages.filter((p) => p.ocr?.pending).length;
  const ocrTotal = wallPages.filter((p) => p.ocr && (p.ocr.pending || p.ocr.status != null)).length;
  const ocrDone = wallPages.filter((p) => p.ocr && !p.ocr.pending && p.ocr.status != null).length;
  const ocrWaits = missing > 0 || lists.some((w) => !SETTLED.has(w.status) && w.status !== "failed" && stageAt(w.stage) <= OCR_STAGE);
  const ocrStep = step(
    "Reading pages without text (OCR)",
    ocrPending ? "running" : ocrWaits ? "waiting" : "done",
    ocrTotal ? `${ocrDone} of ${ocrTotal}` : null,
  );

  return [
    step(UPLOAD, "done", null),
    renderStep,
    contextStep,
    wallStep("Reading wall types", WALL_INFORMATION, WALL_INFORMATION),
    wallStep("Finding wall tags", WALL_IDENTIFICATION, FINAL_RESULTS),
    wallStep("Reading page titles and scales", PAGE_CLASSIFICATION, PAGE_CLASSIFICATION),
    ocrStep,
  ];
}

/** Puts the upload step first, and marks it running while this person's upload is still going. */
function withUpload(steps: ProcessingStep[], uploading: boolean): ProcessingStep[] {
  const list = steps.some((s) => s.label === UPLOAD) ? steps : [step(UPLOAD, "done", null), ...steps];
  return uploading ? list.map((s) => (s.label === UPLOAD ? { ...s, state: "running" as const } : s)) : list;
}

function currentLine(steps: ProcessingStep[], done: boolean): string {
  const running = steps.find((s) => s.state === "running");
  if (running) return running.message ? (running.message.startsWith(running.label) ? running.message : `${running.label}: ${running.message}`) : running.label;
  if (done) return DONE_TEXT;
  const waiting = steps.find((s) => s.state === "waiting");
  if (waiting) return waiting.message ? `${waiting.label} (${waiting.message})` : waiting.label;
  return "Working on the project";
}

export interface ProcessingView {
  /** False until the status is known, and while anything is still processing. */
  done: boolean;
  loaded: boolean;
  steps: ProcessingStep[];
  /** The step on screen now, as one line. */
  now: string;
  /** Shows the popup again (used by a click on a floor plan that is not ready yet). */
  requestOpen: () => void;
}

const ProcessingContext = createContext<ProcessingView | null>(null);

/** The processing status shared with the children of ProcessingPopup. Null outside it. */
export function useProcessing(): ProcessingView | null {
  return useContext(ProcessingContext);
}

const STEP_CLASS: Record<ProcessingStepState, string> = { running: "active", done: "done", failed: "", waiting: "waiting" };

function StepList({ steps }: { steps: ProcessingStep[] }) {
  return (
    <ul className="po-steps">
      {steps.map((s) => (
        <li key={s.key} className={`po-step ${STEP_CLASS[s.state]}`}>
          <span className="po-dot" aria-hidden="true">
            {s.state === "running" ? <span className="po-mini" /> : s.state === "done" ? "✓" : s.state === "failed" ? "!" : ""}
          </span>
          <span>
            {s.label}
            {s.state === "failed" ? (
              <span className="xs error"> · {s.message || "Failed"}</span>
            ) : s.message ? (
              <span className="muted xs"> · {s.message}</span>
            ) : null}
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * Shows what is happening to the uploaded PDFs, step by step, and tells the children whether the floor plans can be opened.
 * It polls the status every 3 s while not done and stops when done. Only this popup's state changes on a poll.
 * `modal`: the person is waiting for it (they uploaded, or opened a plan); the progress covers the page.
 */
export default function ProcessingPopup({ projectId, uploading = false, modal = false, onDone, children }: {
  projectId: string;
  uploading?: boolean;
  modal?: boolean;
  onDone?: (done: boolean) => void;
  children?: ReactNode;
}) {
  const [snap, setSnap] = useState<{ loaded: boolean; done: boolean; steps: ProcessingStep[] }>({ loaded: false, done: false, steps: [] });
  const [attention, setAttention] = useState(modal);
  const [finished, setFinished] = useState(false);
  const rawDone = useRef<boolean | null>(null);
  const seenWork = useRef(false); // a not-done status was read during this visit
  const onDoneRef = useRef(onDone);
  onDoneRef.current = onDone;

  useEffect(() => { if (modal) setAttention(true); }, [modal]);
  useEffect(() => { if (uploading) setAttention(true); }, [uploading]);

  const stop = snap.loaded && snap.done && !uploading;
  useEffect(() => {
    if (stop) return;
    let live = true;
    const tick = async () => {
      try {
        // The project gate first; an older backend does not have it (the call fails), so the status is read the old way.
        const raw = await api<ProcessingGate>(`/projects/${projectId}/processing`).catch(() => null);
        const gate = raw && typeof raw.processing_done === "boolean" && Array.isArray(raw.files) ? raw : null;
        const snapshot = gate ? null : await Promise.all([
          api<PlanFile[]>(`/projects/${projectId}/files`),
          api<{ files: WallDocumentStatus[] }>(`/projects/${projectId}/wall-workflow`),
          api<{ documents: ContextDoc[] }>(`/projects/${projectId}/document-context`).catch(() => ({ documents: null })),
        ]);
        if (!live) return;
        const reading = snapshot
          ? readStatus(null, { files: snapshot[0], workflows: snapshot[1].files, documents: snapshot[2].documents })
          : readStatus(gate, { files: [], workflows: [], documents: null });
        // Without the backend's own gate, a status that is done must hold on a second read before it counts (no flash between stages).
        const done = reading.backend ? reading.done : reading.done && rawDone.current !== false;
        rawDone.current = reading.done;
        setSnap({ loaded: true, done, steps: reading.steps });
      } catch {
        /* keep the last status; the next tick tries again */
      }
    };
    void tick();
    const timer = window.setInterval(() => void tick(), POLL_MS);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [projectId, stop]);

  const done = snap.done && !uploading;
  const steps = useMemo(() => withUpload(snap.steps, uploading), [snap.steps, uploading]);
  const running = steps.some((s) => s.state === "running");
  const now = currentLine(steps, done);

  useEffect(() => {
    if (!snap.loaded) return;
    if (!done) {
      seenWork.current = true;
      return;
    }
    if (seenWork.current) setFinished(true);
  }, [snap.loaded, done]);

  useEffect(() => {
    if (snap.loaded) onDoneRef.current?.(done);
  }, [snap.loaded, done]);

  const requestOpen = useCallback(() => setAttention(true), []);
  const view = useMemo<ProcessingView>(() => ({ done, loaded: snap.loaded, steps, now, requestOpen }),
    [done, snap.loaded, steps, now, requestOpen]);

  const dismiss = () => {
    setAttention(false);
    setFinished(false);
    seenWork.current = false;
  };

  let overlay: ReactNode = null;
  let banner: ReactNode = null;
  if (done) {
    if (attention && finished) {
      overlay = (
        <div className="po-backdrop" role="dialog" aria-modal="true" aria-label="Processing done">
          <div className="po-card">
            <div className="po-check" aria-hidden="true">✓</div>
            <h2>Processing done</h2>
            <p className="muted" role="status">{DONE_TEXT}</p>
            <StepList steps={steps} />
            <button className="primary" onClick={dismiss}>Close</button>
          </div>
        </div>
      );
    }
  } else if (attention && (snap.loaded || uploading)) {
    overlay = (
      <div className="po-backdrop" role="dialog" aria-modal="true" aria-label="Processing the project" aria-live="polite">
        <div className="po-card">
          {running && <div className="po-spinner" aria-hidden="true" />}
          <h2>Processing the project</h2>
          <p className="muted" role="status">{now}</p>
          <StepList steps={steps} />
          {/* Always closable: floor plans stay locked until processing is done, and a step that was never started says so above. */}
          <button className="ghost small" onClick={dismiss}>Close</button>
        </div>
      </div>
    );
  } else if (running) {
    banner = (
      <div className="po-banner" role="status" aria-live="polite">
        <span className="po-mini" aria-hidden="true" />
        <span>A PDF of this project is being processed · {now}</span>
      </div>
    );
  }

  return (
    <ProcessingContext.Provider value={view}>
      {banner}
      {overlay}
      {children}
    </ProcessingContext.Provider>
  );
}

/** A link to a floor plan. Before the processing is done, a click opens the popup instead. */
export function GatedLink({ href, className, children }: { href: string; className?: string; children: ReactNode }) {
  const view = useProcessing();
  const open = view ? view.done : true;
  return (
    <Link
      href={href}
      className={className}
      aria-disabled={open ? undefined : true}
      style={open ? undefined : { opacity: 0.6 }}
      onClick={(e) => {
        if (!open) {
          e.preventDefault();
          view?.requestOpen();
        }
      }}
    >
      {children}
    </Link>
  );
}

/** The reason line shown where floor plans are opened or marked, while the processing is not done. */
export function ProcessingGateLine() {
  const view = useProcessing();
  if (!view || view.done) return null;
  return (
    <p className="small muted" role="status" style={{ margin: "0 0 10px" }}>
      Floor plans open when the processing is done. Now: {view.now}
    </p>
  );
}
