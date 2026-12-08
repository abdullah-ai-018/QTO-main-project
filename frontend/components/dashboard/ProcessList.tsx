"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { ProcessingGate } from "@/lib/types";

const POLL_MS = 2000;

interface Props {
  projectId: string;
  /** True once nothing is left to wait for: finished, or stopped on a step that failed. */
  onSettled: (settled: boolean) => void;
}

/**
 * Everything the server does with the uploaded PDFs, as a checklist that ticks itself off. The steps, their states and
 * their messages come from the project's processing gate (the same one the project page's popup reads); the server runs
 * them on its own, so closing the card does not stop them.
 */
export default function ProcessList({ projectId, onSettled }: Props) {
  const [gate, setGate] = useState<ProcessingGate | null>(null);
  const settledRef = useRef(onSettled);
  settledRef.current = onSettled;

  useEffect(() => {
    let live = true;
    let timer = 0;
    const tick = async () => {
      let again = true;
      try {
        const next = await api<ProcessingGate>(`/projects/${projectId}/processing`);
        if (!live) return;
        setGate(next);
        const steps = next.files.flatMap((f) => f.steps);
        const running = steps.some((s) => s.state === "running");
        const settled = next.processing_done || (!running && steps.some((s) => s.state === "failed"));
        settledRef.current(settled);
        again = !settled || running; // OCR of scanned pages goes on after the plans can be opened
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
  }, [projectId]);

  const files = gate?.files ?? [];
  let row = 0;

  return (
    <div className="dx-proc" aria-live="polite">
      <ul>
        <li className="done" style={{ "--i": row } as React.CSSProperties}>
          <i aria-hidden="true" />
          <span><b>Uploading</b></span>
        </li>
      </ul>
      {!gate && <p className="dx-ready">Starting the processing…</p>}
      {files.map((file) => (
        <div key={file.file_id}>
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
