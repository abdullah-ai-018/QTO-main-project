"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { ProcessingGate, ProcessingStep, RoofProcessingGate, Trade } from "@/lib/types";

const POLL_MS = 2000;

interface Props {
  projectId: string;
  trade?: Trade;
  /** True once nothing is left to wait for: finished, or stopped on a step that failed. */
  onSettled: (settled: boolean) => void;
}

type NormalizedItem = { id: string; filename: string; steps: ProcessingStep[] };

export default function ProcessList({ projectId, trade = "drywall", onSettled }: Props) {
  const [items, setItems] = useState<NormalizedItem[] | null>(null);
  const settledRef = useRef(onSettled);
  settledRef.current = onSettled;

  useEffect(() => {
    let live = true;
    let timer = 0;
    const tick = async () => {
      let again = true;
      try {
        if (trade === "roofing") {
          const next = await api<RoofProcessingGate>(`/roofing/projects/${projectId}/processing`);
          if (!live) return;
          const mapped: NormalizedItem[] = next.documents.map((d) => ({
            id: d.document_id,
            filename: d.filename,
            steps: d.steps,
          }));
          setItems(mapped);
          const steps = mapped.flatMap((f) => f.steps);
          const running = steps.some((s) => s.state === "running");
          const settled = next.processing_done || (!running && steps.some((s) => s.state === "failed"));
          settledRef.current(settled);
          again = !settled || running;
        } else {
          const next = await api<ProcessingGate>(`/projects/${projectId}/processing`);
          if (!live) return;
          const mapped: NormalizedItem[] = next.files.map((f) => ({
            id: f.file_id,
            filename: f.filename,
            steps: f.steps,
          }));
          setItems(mapped);
          const steps = mapped.flatMap((f) => f.steps);
          const running = steps.some((s) => s.state === "running");
          const settled = next.processing_done || (!running && steps.some((s) => s.state === "failed"));
          settledRef.current(settled);
          again = !settled || running; // OCR of scanned pages goes on after the plans can be opened
        }
      } catch {
        /* keep the last status; the next read tries again */
      }
      if (live && again) timer = window.setTimeout(() => void tick(), POLL_MS);
    };
    settledRef.current(false);
    void tick();
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [projectId, trade]);

  const files = items ?? [];
  let row = 0;

  return (
    <div className="dx-proc" aria-live="polite">
      <ul>
        <li className="done" style={{ "--i": row } as React.CSSProperties}>
          <i aria-hidden="true" />
          <span><b>Uploading</b></span>
        </li>
      </ul>
      {!items && <p className="dx-ready">Starting the processing…</p>}
      {files.map((file) => (
        <div key={file.id}>
          {files.length > 1 && <h3>{file.filename}</h3>}
          <ul>
            {file.steps.map((s) => (
              <li key={s.key} className={s.state} style={{ "--i": ++row } as React.CSSProperties}>
                <i aria-hidden="true" />
                <span>
                  <b>{s.label}</b>
                  {s.message && <small>{s.message}</small>}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}
