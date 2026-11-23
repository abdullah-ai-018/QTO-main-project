"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { PlanFile } from "@/lib/types";
import type { WallDocumentStatus } from "./WallDocuments";

interface ContextDoc {
  document_id: string;
  status: string;
  saved_pages: number;
  ready_pages: number;
  page_count: number;
}

type StepState = "waiting" | "active" | "done";

const DONE_AFTER_MS = 4000; // quiet for this long before "all done" is shown, so a hand-over between stages does not flash it

/**
 * Shown in the middle of the screen while an uploaded PDF is being prepared: a turning circle and what is happening now
 * (rendering the pages, saving each page's text, Jev reading the pages and the wall legends, marking the tags).
 * When everything is finished it says so, once.
 */
export default function ProcessingOverlay({ projectId, files, workflows, uploading, modal }: {
  projectId: string;
  files: PlanFile[];
  workflows: WallDocumentStatus[];
  uploading: boolean;
  /** The person who uploaded waits behind the popup; teammates are not blocked, they see a slim notice. */
  modal: boolean;
}) {
  const [context, setContext] = useState<ContextDoc[]>([]);
  const [finished, setFinished] = useState(false);
  const worked = useRef(false); // something was processing while this page was open

  const rendering = files.filter((f) => f.status === "uploaded" || f.status === "processing");
  const pages = files.reduce((sum, f) => sum + (f.page_count || 0), 0);
  const rendered = files.reduce((sum, f) => sum + (f.status === "ready" ? f.page_count || 0 : f.pages_done || 0), 0);
  const analysing = workflows.filter((w) => w.status === "queued" || w.status === "running");
  const contextBusy = context.some((d) => d.status === "indexing");
  const working = uploading || rendering.length > 0 || analysing.length > 0 || contextBusy;
  if (working) worked.current = true;

  // The saved-text status is only asked for while something is working.
  useEffect(() => {
    if (!working) return;
    let live = true;
    const load = () => api<{ documents: ContextDoc[] }>(`/projects/${projectId}/document-context`)
      .then((r) => { if (live) setContext(r.documents); }).catch(() => {});
    void load();
    const timer = setInterval(load, 2500);
    return () => { live = false; clearInterval(timer); };
  }, [working, projectId]);

  // Quiet for a few seconds after having worked: everything is finished.
  useEffect(() => {
    if (working) {
      setFinished(false);
      return;
    }
    if (!worked.current) return;
    const timer = setTimeout(() => setFinished(true), DONE_AFTER_MS);
    return () => clearTimeout(timer);
  }, [working]);

  const classified = analysing.reduce((sum, w) => sum + w.pages.filter((p) => p.kind).length, 0);
  const classifying = analysing.length ? analysing.reduce((sum, w) => sum + w.page_count, 0) : 0;
  const reading = analysing.some((w) => w.stage !== "page_classification" && w.stage !== "pdf_upload");
  const savedPages = context.reduce((sum, d) => sum + (d.saved_pages || 0), 0);
  const contextPages = context.reduce((sum, d) => sum + (d.page_count || 0), 0);

  const steps: { label: string; detail: string; state: StepState }[] = [
    {
      label: "Rendering the PDF pages",
      detail: uploading && !files.length ? "Uploading the PDF" : pages ? `${rendered} of ${pages} pages` : "",
      state: uploading || rendering.length ? "active" : "done",
    },
    {
      label: "Saving the text of every page (context for the chatbot)",
      detail: contextPages ? `${savedPages} of ${contextPages} pages saved` : "",
      state: contextBusy ? "active" : rendering.length || uploading ? "waiting" : "done",
    },
    {
      label: "Jev: reading each page and its type",
      detail: classifying ? `${classified} of ${classifying} pages` : "",
      state: analysing.length && !reading ? "active" : analysing.length && reading ? "done" : rendering.length || uploading ? "waiting" : "done",
    },
    {
      label: "Jev: reading the wall legends and marking the wall tags on the floor plans",
      detail: reading ? "this takes a few minutes" : "",
      state: reading ? "active" : analysing.length || rendering.length || uploading ? "waiting" : "done",
    },
  ];
  const now = steps.find((s) => s.state === "active");

  if (!modal) {
    if (!working) return null;
    return (
      <div className="po-banner" role="status" aria-live="polite">
        <span className="po-mini" aria-hidden="true" />
        <span>A PDF of this project is being prepared{now ? ` · ${now.label}${now.detail ? ` · ${now.detail}` : ""}` : ""}. Jev runs once for everyone: when it is done, every teammate can work on it.</span>
      </div>
    );
  }
  if (finished && !working) {
    return (
      <div className="po-backdrop" role="dialog" aria-modal="true" aria-label="Project ready">
        <div className="po-card">
          <div className="po-check" aria-hidden="true">✓</div>
          <h2>Your project is ready</h2>
          <p className="muted">
            The pages are rendered, Jev has finished reading them, and the context of every page is saved.
            The chatbot can start its work from the floor plans.
          </p>
          <button className="primary" onClick={() => { worked.current = false; setFinished(false); }}>Open the floor plans</button>
        </div>
      </div>
    );
  }
  if (!working) return null;
  return (
    <div className="po-backdrop" role="dialog" aria-modal="true" aria-label="Preparing your project" aria-live="polite">
      <div className="po-card">
        <div className="po-spinner" aria-hidden="true" />
        <h2>Preparing your project</h2>
        <p className="muted" role="status">{now ? `${now.label}${now.detail ? ` · ${now.detail}` : ""}` : "Almost there"}</p>
        <ul className="po-steps">
          {steps.map((s) => (
            <li key={s.label} className={`po-step ${s.state}`}>
              <span className="po-dot" aria-hidden="true">{s.state === "done" ? "✓" : ""}</span>
              <span>{s.label}{s.detail && s.state !== "waiting" ? <span className="muted xs"> · {s.detail}</span> : null}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
