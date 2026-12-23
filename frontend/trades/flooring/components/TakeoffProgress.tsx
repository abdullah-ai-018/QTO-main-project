"use client";

import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import { usePopup } from "@/lib/popup";
import type { JobProgress } from "../lib/analyzeJob";

const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

/** "Working on it": shown while the plan is read. Closing it (X, Escape, the button) stops waiting for the result. */
export default function TakeoffProgress({ progress, startedAt, onClose }: { progress: JobProgress; startedAt: number; onClose: () => void }) {
  const box = usePopup<HTMLDivElement>(onClose);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const counted = progress.total > 0;
  const done = Math.min(Math.max(progress.done, 0), progress.total);
  return (
    <div className="po-backdrop" role="dialog" aria-modal="true" aria-label="Working on the takeoff">
      <div ref={box} className="po-card" tabIndex={-1}>
        <button type="button" className="ghost icon small popup-x" onClick={onClose} aria-label="Stop waiting" title="Stop waiting (Esc)">
          <Icon name="close" size={14} />
        </button>
        <div className="po-spinner" aria-hidden="true" />
        <h2>Working on it</h2>
        <p className="muted" role="status" aria-live="polite">{progress.step || "Starting the takeoff"}</p>
        <div className={`fl-progress${counted ? "" : " wait"}`} role="progressbar" aria-label="Takeoff progress"
          aria-valuemin={counted ? 0 : undefined} aria-valuemax={counted ? progress.total : undefined} aria-valuenow={counted ? done : undefined}>
          <i style={counted ? { width: `${(done / progress.total) * 100}%` } : undefined} />
        </div>
        <p className="xs muted">
          {counted ? `${done} of ${progress.total} · ` : ""}{clock(Math.max(0, Math.floor((now - startedAt) / 1000)))} elapsed · usually 1 to 3 minutes
        </p>
        <button type="button" className="ghost small" onClick={onClose}>Stop waiting</button>
      </div>
    </div>
  );
}
