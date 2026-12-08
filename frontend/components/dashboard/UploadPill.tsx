"use client";

import { useEffect, useRef, useState } from "react";

export type UploadState = "idle" | "uploading" | "done";

interface Props {
  state: UploadState;
  /** Percent of the file the browser has really sent (0 to 100). */
  sent: number;
  /** The server has answered: the file is saved. */
  saved: boolean;
  filename: string;
  onFiles: (files: File[]) => void;
  /** Called once the "Uploaded" tick has played. */
  onDone: () => void;
}

const WIDTH = 330;

/** The PDF as a small paper card. */
export function PdfCard() {
  return (
    <span className="up-card" aria-hidden="true">
      <i /><i /><i />
      <b>PDF</b>
    </span>
  );
}

/**
 * The upload button: drop or pick a PDF; the pill swells toward the file and swallows it, the file travels across with
 * the percentage, the pill turns green, and it closes down to a tick. The percentage shown never runs ahead of what the
 * browser has actually sent; it only eases toward it, so a small file can still be seen moving.
 */
export default function UploadPill({ state, sent, saved, filename, onFiles, onDone }: Props) {
  const [over, setOver] = useState(false);
  const [shown, setShown] = useState(0);
  const [phase, setPhase] = useState<"travel" | "fill" | "wait" | "tick">("travel");
  const input = useRef<HTMLInputElement>(null);
  const done = useRef(onDone);
  done.current = onDone;
  const target = useRef(0);
  target.current = sent;

  useEffect(() => {
    if (state !== "uploading") return;
    setShown(0);
    setPhase("travel");
    let frame = 0;
    let value = 0;
    let last = performance.now();
    const tick = (now: number) => {
      const step = ((now - last) / 1000) * 70; // at most 70 percent a second
      last = now;
      value = Math.min(target.current, value + step);
      setShown(value);
      if (value < 99.9) frame = requestAnimationFrame(tick);
      else setPhase("fill");
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [state, filename]);

  useEffect(() => {
    if (state !== "uploading") return;
    if (phase === "fill") {
      const t = window.setTimeout(() => setPhase("wait"), 650);
      return () => window.clearTimeout(t);
    }
    if (phase === "wait" && saved) {
      const t = window.setTimeout(() => setPhase("tick"), 800);
      return () => window.clearTimeout(t);
    }
    if (phase === "tick") {
      const t = window.setTimeout(() => done.current(), 1400);
      return () => window.clearTimeout(t);
    }
  }, [state, phase, saved]);

  const pick = (list: FileList | null) => { if (list?.length) onFiles(Array.from(list)); };
  const ticked = state === "done" || (state === "uploading" && phase === "tick");
  const green = state === "uploading" && phase !== "travel";
  const travelling = state === "uploading" && phase === "travel";
  const x = 42 + (shown / 100) * (WIDTH - 84);
  const className = ["up", state, over ? "over" : "", green ? "green" : "", ticked ? "ticked" : ""].join(" ").trim();

  return (
    <div className={className}
      onDragOver={(e) => { if (state === "idle") { e.preventDefault(); setOver(true); } }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOver(false); }}
      onDrop={(e) => { if (state === "idle") { e.preventDefault(); setOver(false); pick(e.dataTransfer.files); } }}>
      {/* the liquid white rim: the pill and the bulge around the file melt into one shape */}
      <svg width="0" height="0" aria-hidden="true">
        <filter id="up-goo">
          <feGaussianBlur in="SourceGraphic" stdDeviation="9" result="blur" />
          <feColorMatrix in="blur" values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 24 -11" />
        </filter>
      </svg>
      <div className="up-stage">
        <div className="up-goo" aria-hidden="true">
          <span className="up-rim" />
          {!ticked && !green && <span className="up-blob" style={travelling ? { left: x + 20 } : undefined} />}
        </div>
        <button type="button" className="up-pill" disabled={state !== "idle"} onClick={() => input.current?.click()}
          aria-label={state === "idle" ? "Choose a PDF to upload" : `Uploading ${filename}`}>
          <span className="up-green" />
          {state === "idle" && (
            <>
              <span className="up-icon"><svg viewBox="0 0 24 24"><path d="M7 18a4 4 0 0 1-.6-7.96A6 6 0 0 1 18 9a4.5 4.5 0 0 1-.5 9M12 12v8M9 15l3-3 3 3" /></svg></span>
              <span className="up-text">{over ? "Release to upload" : "Drop file to upload"}</span>
            </>
          )}
          {travelling && <span className="up-name">{filename}</span>}
          {state === "uploading" && phase === "wait" && (
            <svg className="up-wait" viewBox="0 0 24 24"><path pathLength={1} d="M7 18a4 4 0 0 1-.6-7.96A6 6 0 0 1 18 9a4.5 4.5 0 0 1-.5 9H7" /></svg>
          )}
          {ticked && (
            <span className="up-ok">
              <svg viewBox="0 0 24 24"><path pathLength={1} d="M5 12.5l4.5 4.5L19 7.5" /></svg>
              Uploaded
              <i /><i /><i /><i /><i /><i />
            </span>
          )}
        </button>
        {(state === "idle" || travelling) && (
          <span className={`up-file ${travelling ? "inside" : ""}`} style={travelling ? { left: x } : undefined}><PdfCard /></span>
        )}
        {state === "uploading" && !ticked && (
          <span className="up-pct" style={{ left: travelling ? x : WIDTH - 42 }}>{Math.round(shown)}%</span>
        )}
      </div>
      <p className="up-live" role="status">{state === "uploading" ? (ticked ? "Uploaded" : `${Math.round(shown)} percent`) : ""}</p>
      <input ref={input} type="file" accept="application/pdf,.pdf" multiple hidden
        onChange={(e) => { pick(e.target.files); e.target.value = ""; }} />
    </div>
  );
}
