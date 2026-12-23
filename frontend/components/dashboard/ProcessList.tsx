"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { ProcessingGate, TradePipelineState } from "@/lib/types";

const POLL_MS = 2000;

export interface GateSummary {
  sharedDone: boolean;
  anyTradeReady: boolean;
  allSettled: boolean;
  hasFailures: boolean;
  trades: TradePipelineState[];
}

interface Props {
  projectId: string;
  /** True once shared + trade pipelines have nothing actively running/queued (finished or stopped with failure). */
  onSettled: (settled: boolean) => void;
  onGateChange?: (summary: GateSummary) => void;
}

const STATUS_LABEL: Record<TradePipelineState["status"], string> = {
  queued: "Queued",
  running: "In progress",
  completed: "Completed",
  warning: "Completed with warnings",
  failed: "Failed",
};

function tradeSummaryLine(tp: TradePipelineState): string {
  const activeIdx = tp.stages.findIndex((s) => s.state === "running");
  if (activeIdx >= 0) {
    const active = tp.stages[activeIdx];
    return `Step ${activeIdx + 1}/${tp.stages.length}: ${active.label}`;
  }
  if (tp.status === "queued") {
    return "Waiting for shared document processing";
  }
  if (tp.status === "failed") {
    return tp.error || "Processing failed. Click Retry to run again.";
  }
  if (tp.status === "warning") {
    return tp.warnings[0] || `Completed with warnings (${tp.identified_sheets.length} sheet(s) found)`;
  }
  return tp.identified_sheets.length
    ? `${tp.identified_sheets.length} valid sheet(s) identified (${tp.identified_sheets.slice(0, 4).map((s) => s.sheet_number).join(", ")}${tp.identified_sheets.length > 4 ? "…" : ""})`
    : `All ${tp.stages.length} stages completed`;
}

/**
 * Shows the main document processing milestones and one clean main status row per selected trade.
 * Granular backend stages stay collapsed inside optional `<details>` so the processing popup stays concise.
 */
export default function ProcessList({ projectId, onSettled, onGateChange }: Props) {
  const [gate, setGate] = useState<ProcessingGate | null>(null);
  const [retrying, setRetrying] = useState<Record<string, boolean>>({});
  const [retryErr, setRetryErr] = useState("");
  const [pollTick, setPollTick] = useState(0);
  const settledRef = useRef(onSettled);
  settledRef.current = onSettled;
  const gateRef = useRef(onGateChange);
  gateRef.current = onGateChange;

  const summarize = useCallback((next: ProcessingGate): { settled: boolean; summary: GateSummary } => {
    const files = next.files ?? [];
    const sharedSteps = files.flatMap((f) => f.shared_steps ?? f.steps ?? []);
    const sharedRunning = sharedSteps.some((s) => s.state === "running" && s.key !== "ocr" && s.key !== "title_block");
    const sharedDone = next.shared_done !== undefined
      ? Boolean(next.shared_done)
      : (next.processing_done && !sharedRunning);

    const trades = next.trades ?? [];
    const tradeRunningOrQueued = trades.some((t) => t.status === "queued" || t.status === "running");
    const anyTradeReady = trades.length > 0
      ? trades.some((t) => t.ready_to_open)
      : sharedDone;
    const allTradesSettled = !tradeRunningOrQueued;
    const hasFailures = trades.some((t) => t.status === "failed");

    const settled = Boolean(sharedDone && allTradesSettled);
    return {
      settled,
      summary: {
        sharedDone,
        anyTradeReady,
        allSettled: settled,
        hasFailures,
        trades,
      },
    };
  }, []);

  useEffect(() => {
    let live = true;
    let timer = 0;
    const tick = async () => {
      let again = true;
      try {
        const next = await api<ProcessingGate>(`/projects/${projectId}/processing`);
        if (!live) return;
        setGate(next);
        const { settled, summary } = summarize(next);
        settledRef.current(settled);
        gateRef.current?.(summary);
        const ocrOrBgRunning = (next.files ?? [])
          .flatMap((f) => f.shared_steps ?? f.steps ?? [])
          .some((s) => s.state === "running");
        again = !settled || ocrOrBgRunning;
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
  }, [projectId, pollTick, summarize]);

  async function retryTrade(fileId: string, trade: string) {
    const key = `${fileId}:${trade}`;
    setRetrying((m) => ({ ...m, [key]: true }));
    setRetryErr("");
    try {
      await api(`/files/${fileId}/trades/${trade}/retry`, { method: "POST" });
      setPollTick((n) => n + 1);
    } catch (e) {
      setRetryErr((e as Error).message);
    } finally {
      setRetrying((m) => ({ ...m, [key]: false }));
    }
  }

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
      {retryErr && <p className="dx-error" role="alert" style={{ marginBottom: 8 }}>{retryErr}</p>}
      {files.map((file) => {
        const sharedSteps = file.shared_steps ?? file.steps ?? [];
        const tradePipelines = file.trade_pipelines ?? [];
        return (
          <div key={file.file_id}>
            {files.length > 1 && <h3>{file.filename}</h3>}
            <ul>
              {sharedSteps.map((s) => (
                <li key={s.key} className={s.state} style={{ "--i": ++row } as React.CSSProperties}>
                  <i aria-hidden="true" />
                  <span>
                    <b>{s.label}</b>
                    {s.message && <small>{s.message}</small>}
                  </span>
                </li>
              ))}
            </ul>
            {tradePipelines.length > 0 && (
              <div className="dx-proc-trade">
                <ul>
                  {tradePipelines.map((tp) => {
                    const rKey = `${file.file_id}:${tp.trade}`;
                    const doneCount = tp.stages.filter((s) => s.state === "completed" || s.state === "warning").length;
                    return (
                      <li key={tp.trade} className={tp.status} data-trade-pipeline={tp.trade} style={{ "--i": ++row } as React.CSSProperties}>
                        <i aria-hidden="true" />
                        <span style={{ flex: 1, minWidth: 0 }}>
                          <span className="dx-proc-head" style={{ marginBottom: 2 }}>
                            <b>{tp.label}</b>
                            <span className="dx-proc-meta">
                              <span className={`dx-proc-tag ${tp.status}`}>{STATUS_LABEL[tp.status]}</span>
                              {tp.can_retry && (
                                <button
                                  type="button"
                                  className="dx-proc-retry"
                                  disabled={Boolean(retrying[rKey])}
                                  onClick={() => void retryTrade(file.file_id, tp.trade)}
                                >
                                  {retrying[rKey] ? "Retrying…" : "Retry"}
                                </button>
                              )}
                            </span>
                          </span>
                          <small>{tradeSummaryLine(tp)}</small>
                          <details className="dx-proc-sheets" style={{ marginTop: 4, marginBottom: 0 }}>
                            <summary>
                              Details ({doneCount}/{tp.stages.length} steps
                              {tp.identified_sheets.length ? ` · ${tp.identified_sheets.length} sheet(s)` : ""})
                            </summary>
                            <ul>
                              {tp.stages.map((st) => (
                                <li key={st.key}>
                                  {st.state === "completed" ? "✓" : st.state === "failed" ? "✗" : st.state === "warning" ? "!" : "·"}{" "}
                                  {st.label}{st.message ? ` — ${st.message}` : ""}
                                </li>
                              ))}
                              {tp.identified_sheets.map((sh) => (
                                <li key={`sh-${sh.sheet_id}`}>
                                  Sheet P{sh.page_number} · {sh.sheet_number} ({sh.category})
                                </li>
                              ))}
                            </ul>
                          </details>
                        </span>
                      </li>
                    );
                  })}
                </ul>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
