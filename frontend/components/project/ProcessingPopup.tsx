"use client";

import Link from "next/link";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Icon from "@/components/layout/Icon";
import { api } from "@/lib/api";
import { usePopup } from "@/lib/popup";
import type { ProcessingGate, ProcessingStep, ProcessingStepState, RoofProcessingGate, Trade } from "@/lib/types";

/** The text the owner asked for when everything is finished. */
const DONE_TEXT = "Done. You can open the floor plans now.";
const UPLOAD = "Uploading";
const POLL_MS = 3000;
const WARNED_POLL_MS = 10000; // done with a failed step: a retry on the project page changes it again

/** The backend's step, with the label of its PDF when the project has more than one. */
function fromBackend(steps: ProcessingStep[], filename: string | null): ProcessingStep[] {
  return steps.map((s) => ({
    key: s.key,
    label: filename ? `${filename}: ${s.label}` : s.label,
    state: s.state,
    message: s.message || null,
  }));
}

const step = (label: string, state: ProcessingStepState, message: string | null): ProcessingStep => ({ key: label, label, state, message });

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
  /** The messages of the steps that failed. They do not lock the floor plans. */
  warnings: string[];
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

/** A card on the dimmed backdrop, with its X in the corner. Escape and the X close it; the focus comes back afterwards. */
function DialogCard({ label, live = false, onClose, children }: { label: string; live?: boolean; onClose: () => void; children: ReactNode }) {
  const box = usePopup<HTMLDivElement>(onClose);
  return (
    <div className="po-backdrop" role="dialog" aria-modal="true" aria-label={label} aria-live={live ? "polite" : undefined}>
      <div ref={box} className="po-card" tabIndex={-1}>
        <button type="button" className="ghost icon small popup-x" onClick={onClose} aria-label="Close" title="Close (Esc)">
          <Icon name="close" size={14} />
        </button>
        {children}
      </div>
    </div>
  );
}

/**
 * Shows what is happening to the uploaded PDFs, step by step, and tells the children whether the floor plans can be opened.
 * The status is the project's gate (GET /projects/{id}/processing); it is polled every 3 s while not done and stops when done.
 * Only this popup's state changes on a poll.
 * `modal`: the person is waiting for it (they uploaded, or opened a plan); the progress covers the page.
 */
export default function ProcessingPopup({ projectId, trade = "drywall", uploading = false, modal = false, onDone, children }: {
  projectId: string;
  trade?: Trade;
  uploading?: boolean;
  modal?: boolean;
  onDone?: (done: boolean) => void;
  children?: ReactNode;
}) {
  const [snap, setSnap] = useState<{ loaded: boolean; done: boolean; steps: ProcessingStep[] }>({ loaded: false, done: false, steps: [] });
  const [attention, setAttention] = useState(modal);
  const [finished, setFinished] = useState(false);
  const seenWork = useRef(false); // a not-done status was read during this visit
  const onDoneRef = useRef(onDone);
  onDoneRef.current = onDone;

  useEffect(() => { if (modal) setAttention(true); }, [modal]);
  // An upload is in progress: the popup opens, and what it read before the upload no longer counts. When the upload ends,
  // the status is read again (a "done" read before the file existed would otherwise stay on screen with nothing to show).
  useEffect(() => {
    if (uploading) { setAttention(true); return; }
    setSnap({ loaded: false, done: false, steps: [] });
  }, [uploading]);

  const warned = snap.steps.some((s) => s.state === "failed");
  // OCR of scanned pages goes on after the floor plans open, so the status is read until nothing runs any more.
  const background = snap.steps.some((s) => s.state === "running");
  const stop = snap.loaded && snap.done && !uploading && !warned && !background;
  useEffect(() => {
    if (stop) return;
    const controller = new AbortController();
    let timer: number | undefined;
    const interval = snap.done && !uploading ? WARNED_POLL_MS : POLL_MS;
    const tick = async () => {
      try {
        if (trade === "roofing") {
          const gate = await api<RoofProcessingGate>(`/roofing/projects/${projectId}/processing`, { signal: controller.signal });
          if (controller.signal.aborted) return;
          const docs = gate.documents ?? [];
          const several = docs.length > 1;
          setSnap({
            loaded: true,
            done: gate.processing_done === true,
            steps: docs.flatMap((d) => fromBackend(d.steps ?? [], several ? d.filename : null)),
          });
        } else {
          const gate = await api<ProcessingGate>(`/projects/${projectId}/processing`, { signal: controller.signal });
          if (controller.signal.aborted) return;
          const files = gate.files ?? [];
          const several = files.length > 1;
          setSnap({
            loaded: true,
            done: gate.processing_done === true,
            steps: files.flatMap((f) => fromBackend(f.steps ?? [], several ? f.filename : null)),
          });
        }
      } catch {
        /* keep the last status; the next tick tries again */
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(tick, interval);
      }
    };
    void tick();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [projectId, trade, stop, snap.done, uploading]);

  const done = snap.done && !uploading;
  const steps = useMemo(() => withUpload(snap.steps, uploading), [snap.steps, uploading]);
  const running = steps.some((s) => s.state === "running");
  const now = currentLine(steps, done);
  const warnings = useMemo(
    () => [...new Set(steps.filter((s) => s.state === "failed" && s.message && !s.message.startsWith("Not run")).map((s) => s.message as string))],
    [steps]);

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
  const view = useMemo<ProcessingView>(() => ({ done, loaded: snap.loaded, steps, warnings, now, requestOpen }),
    [done, snap.loaded, steps, warnings, now, requestOpen]);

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
        <DialogCard label="Processing done" onClose={dismiss}>
          <div className="po-check" aria-hidden="true">✓</div>
          <h2>Processing done</h2>
          <p className="muted" role="status">{DONE_TEXT}{running && " Scanned pages are still being read in the background."}</p>
          <StepList steps={steps} />
          <button className="primary" onClick={dismiss}>Close</button>
        </DialogCard>
      );
    } else if (running) {
      banner = (
        <div className="po-banner" role="status" aria-live="polite">
          <span className="po-mini" aria-hidden="true" />
          <span>In the background, you can keep working · {now}</span>
        </div>
      );
    }
  } else if (attention && (snap.loaded || uploading)) {
    overlay = (
      <DialogCard label="Processing the project" live onClose={dismiss}>
        {running && <div className="po-spinner" aria-hidden="true" />}
        <h2>Processing the project</h2>
        <p className="muted" role="status">{now}</p>
        <StepList steps={steps} />
        {/* Always closable: floor plans stay locked until processing is done, and a step that was never started says so above. */}
        <button className="ghost small" onClick={dismiss}>Close</button>
      </DialogCard>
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
export function GatedLink({ href, className, delay, children }: { href: string; className?: string; delay?: number; children: ReactNode }) {
  const view = useProcessing();
  const open = view ? view.done : true;
  return (
    <Link
      href={href}
      className={className}
      aria-disabled={open ? undefined : true}
      style={{ animationDelay: delay === undefined ? undefined : `${delay}ms`, ...(open ? null : { opacity: 0.6 }) }}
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
  if (!view) return null;
  if (view.done) {
    return view.warnings.length ? (
      <div role="alert" style={{ margin: "0 0 10px" }}>
        {view.warnings.map((warning) => <p key={warning} className="small error" style={{ margin: 0 }}>{warning}</p>)}
      </div>
    ) : null;
  }
  return (
    <p className="small muted" role="status" style={{ margin: "0 0 10px" }}>
      Floor plans open when the processing is done. Now: {view.now}
    </p>
  );
}
