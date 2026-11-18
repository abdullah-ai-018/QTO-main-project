"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { AiRun, AiStatus, Classification, ClassificationDraft, Sheet } from "@/lib/types";

export function useAiStatus(): AiStatus | null {
  const [status, setStatus] = useState<AiStatus | null>(null);
  useEffect(() => {
    api<AiStatus>("/ai/status").then(setStatus).catch(() => setStatus(null));
  }, []);
  return status;
}

const pending = (r: AiRun) => r.status === "queued" || r.status === "running";

/** Poll one run until it finishes. */
export function useAiRun(runId: string | null): AiRun | null {
  const [run, setRun] = useState<AiRun | null>(null);
  useEffect(() => {
    if (!runId) {
      setRun(null);
      return;
    }
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const r = await api<AiRun>(`/ai/runs/${runId}`);
        if (stop) return;
        setRun(r);
        if (pending(r)) timer = setTimeout(tick, 1500);
      } catch {
        if (!stop) timer = setTimeout(tick, 3000);
      }
    };
    tick();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [runId]);
  return run;
}

export function AiOffNote({ status }: { status: AiStatus | null }) {
  if (!status || status.enabled) return null;
  return (
    <span className="small muted" title="Add ANTHROPIC_API_KEY to .env and restart the backend and worker">
      AI is off (no API key)
    </span>
  );
}

const SHEET_TYPE_LABEL: Record<string, string> = {
  floor_plan: "Floor plan", reflected_ceiling_plan: "RCP", partition_types: "Partition types",
  door_schedule: "Door schedule", finish_schedule: "Finish schedule", wall_sections: "Wall sections",
  details: "Details", elevations: "Elevations", cover: "Cover", site_plan: "Site plan", notes: "Notes", other: "Other",
};
export const sheetTypeLabel = (t: string | null) => (t ? SHEET_TYPE_LABEL[t] || t : "");

// ------------------------------------------------------------------ title blocks

/** "Read title blocks" button plus a review table of AI suggestions for sheet number/title/scale. */
export function AiSheetReview({ projectId, sheets, onApplied }: {
  projectId: string;
  sheets: Sheet[];
  onApplied: () => void;
}) {
  const status = useAiStatus();
  const [runs, setRuns] = useState<AiRun[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const all = await api<AiRun[]>(`/projects/${projectId}/ai/runs?kind=sheet_info`);
    // Keep only the newest run per sheet.
    const seen = new Set<string>();
    setRuns(all.filter((r) => r.sheet_id && !seen.has(r.sheet_id) && seen.add(r.sheet_id)));
    return all;
  }, [projectId]);

  useEffect(() => {
    load().catch(() => {});
  }, [load]);

  const working = runs.some(pending);
  useEffect(() => {
    if (!working) return;
    const t = setInterval(() => load().catch(() => {}), 2000);
    return () => clearInterval(t);
  }, [working, load]);

  const unread = sheets.filter((s) => !runs.some((r) => r.sheet_id === s.id && r.status !== "failed"));

  async function start() {
    setError("");
    if (!unread.length) return;
    if (!confirm(`Send ${unread.length} sheet(s) to Claude to read the title blocks? This uses API credits.`)) return;
    setBusy(true);
    try {
      await api(`/projects/${projectId}/ai/sheet-info`, { body: { only_new: true } });
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function apply(run: AiRun) {
    await api(`/ai/runs/${run.id}/apply-sheet-info`, { body: { fields: ["number", "title", "scale", "type"] } });
  }

  async function applyAll() {
    setBusy(true);
    try {
      for (const r of runs.filter((x) => x.status === "done")) await apply(r);
      await load();
      onApplied();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function retry(r: AiRun) {
    await api(`/ai/runs/${r.id}/retry`, { method: "POST" });
    await load();
  }

  const sheetMap = new Map(sheets.map((s) => [s.id, s]));
  const toReview = runs.filter((r) => r.status === "done" || r.status === "failed" || pending(r));
  const doneCount = runs.filter((r) => r.status === "done").length;
  const tokens = runs.reduce((n, r) => n + r.input_tokens + r.output_tokens, 0);

  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="row">
        <h2 style={{ margin: 0 }}>Read title blocks with AI</h2>
        <span className="spacer" />
        <AiOffNote status={status} />
        {doneCount > 0 && <button disabled={busy} onClick={applyAll}>Accept all ({doneCount})</button>}
        <button className="primary" disabled={!status?.enabled || busy || working || !unread.length} onClick={start}>
          {working ? "Reading..." : `Read title blocks${unread.length ? ` (${unread.length})` : ""}`}
        </button>
      </div>
      <p className="small muted" style={{ margin: "6px 0 0" }}>
        Fills in sheet numbers, titles, sheet types and scales. You review every change before it is saved.
        {tokens > 0 && ` Tokens used so far: ${tokens.toLocaleString()}.`}
      </p>
      {error && <div className="error">{error}</div>}
      {toReview.length > 0 && (
        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table>
            <thead>
              <tr><th>Sheet now</th><th>AI number</th><th>AI title</th><th>Type</th><th>AI scale</th><th>Confidence</th><th></th></tr>
            </thead>
            <tbody>
              {toReview.map((r) => {
                const s = r.sheet_id ? sheetMap.get(r.sheet_id) : undefined;
                const p = r.result?.proposal;
                return (
                  <tr key={r.id}>
                    <td><strong>{s?.number}</strong> <span className="muted small">{s?.title}</span></td>
                    {pending(r) && <td colSpan={5} className="muted">Reading...</td>}
                    {r.status === "failed" && <td colSpan={5} className="error">{r.error}</td>}
                    {r.status === "done" && (
                      <>
                        <td>{p?.number || "-"}</td>
                        <td>{p?.title || "-"}</td>
                        <td>{sheetTypeLabel(p?.sheet_type)}</td>
                        <td>
                          {p?.scale_text || "None"}
                          {s && ["calibrated", "preset"].includes(s.scale_source) && p?.scale_text && (
                            <span className="small muted" title="Your manual scale is kept"> (kept yours)</span>
                          )}
                        </td>
                        <td><span className={`badge ${r.result?.confidence === "high" ? "ok" : "warn"}`}>{r.result?.confidence}</span></td>
                      </>
                    )}
                    <td className="num">
                      {r.status === "done" && (
                        <button onClick={async () => { await apply(r); await load(); onApplied(); }}>Accept</button>
                      )}
                      {r.status === "failed" && <button onClick={() => retry(r)}>Retry</button>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ legend / schedule

/** Review modal for wall types or door openings Claude read from a region. */
export function AiExtractModal({ runId, classifications, onClose, onCreated }: {
  runId: string;
  classifications: Classification[];
  onClose: () => void;
  onCreated: (created: Classification[]) => void;
}) {
  const run = useAiRun(runId);
  const [drafts, setDrafts] = useState<(ClassificationDraft & { keep: boolean })[]>([]);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (run?.status === "done" && drafts.length === 0) {
      const props: ClassificationDraft[] = run.result?.proposals || [];
      setDrafts(props.map((p) => ({ ...p, keep: !p.exists })));
    }
  }, [run, drafts.length]);

  const isWalls = run?.kind === "wall_types";
  const walls = classifications.filter((c) => c.kind === "linear");
  const set = (i: number, patch: Partial<ClassificationDraft & { keep: boolean }>) =>
    setDrafts((ds) => ds.map((d, j) => (j === i ? { ...d, ...patch } : d)));

  async function create() {
    const items = drafts.filter((d) => d.keep).map(({ keep, exists, ...rest }) => rest); // eslint-disable-line @typescript-eslint/no-unused-vars
    if (!items.length) return;
    setSaving(true);
    setError("");
    try {
      const created = await api<Classification[]>(`/ai/runs/${runId}/apply-classifications`, { body: { items } });
      onCreated(created);
    } catch (e) {
      setError((e as Error).message);
      setSaving(false);
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2 style={{ margin: 0 }}>{isWalls ? "Wall types from legend" : "Openings from door schedule"}</h2>
          <span className="badge ai">AI</span>
          <span className="spacer" />
          <button className="ghost" onClick={onClose}>✕</button>
        </div>
        <div className="modal-body">
          {(!run || run.status === "queued" || run.status === "running") && <p className="muted">Claude is reading the region...</p>}
          {run?.status === "failed" && <div className="error">{run.error}</div>}
          {run?.status === "done" && drafts.length === 0 && (
            <p className="muted">Nothing found in this region. Try selecting the legend or schedule more tightly.</p>
          )}
          {run?.result?.notes && <p className="small muted">AI notes: {run.result.notes}</p>}
          {drafts.length > 0 && (
            <>
              <p className="small muted" style={{ marginTop: 0 }}>
                Check every row against the drawing. Untick anything wrong, fix numbers, then create.
                {isWalls ? " Wall height is not in most legends, so set it here." : " Pick the wall type each opening size sits in to deduct its board."}
              </p>
              <div className="table-wrap">
                <table>
                  <thead>
                    {isWalls ? (
                      <tr><th></th><th>Name</th><th>Height ft</th><th>Sides</th><th>Layers</th><th>Studs @ in</th><th>Details</th></tr>
                    ) : (
                      <tr><th></th><th>Name</th><th>W ft</th><th>H ft</th><th>Sched qty</th><th>Deduct from wall</th><th>Details</th></tr>
                    )}
                  </thead>
                  <tbody>
                    {drafts.map((d, i) => (
                      <tr key={i} className={d.keep ? "" : "dim"}>
                        <td><input type="checkbox" checked={d.keep} onChange={(e) => set(i, { keep: e.target.checked })} /></td>
                        <td style={{ minWidth: 260 }}>
                          <input value={d.name} onChange={(e) => set(i, { name: e.target.value })} />
                          {d.exists && <span className="badge warn small">tag already exists</span>}
                        </td>
                        {isWalls ? (
                          <>
                            <td><input type="number" step="any" value={d.height_ft} onChange={(e) => set(i, { height_ft: e.target.valueAsNumber })} /></td>
                            <td><input type="number" min={0} max={2} value={d.sides} onChange={(e) => set(i, { sides: e.target.valueAsNumber })} /></td>
                            <td><input type="number" min={0} max={6} value={d.layers} onChange={(e) => set(i, { layers: e.target.valueAsNumber })} /></td>
                            <td><input type="number" step="any" value={d.stud_spacing_in} onChange={(e) => set(i, { stud_spacing_in: e.target.valueAsNumber })} /></td>
                          </>
                        ) : (
                          <>
                            <td><input type="number" step="any" value={d.opening_width_ft ?? ""} onChange={(e) => set(i, { opening_width_ft: e.target.valueAsNumber })} /></td>
                            <td><input type="number" step="any" value={d.opening_height_ft ?? ""} onChange={(e) => set(i, { opening_height_ft: e.target.valueAsNumber })} /></td>
                            <td><input type="number" min={0} value={d.schedule_qty ?? ""} onChange={(e) => set(i, { schedule_qty: e.target.valueAsNumber })} /></td>
                            <td>
                              <select value={d.deduct_from_id || ""} onChange={(e) => set(i, { deduct_from_id: e.target.value || null })}>
                                <option value="">Don&apos;t deduct</option>
                                {walls.map((w) => <option key={w.id} value={w.id}>{w.name.slice(0, 50)}</option>)}
                              </select>
                            </td>
                          </>
                        )}
                        <td className="small muted" style={{ maxWidth: 320 }}>{d.notes}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          {error && <div className="error">{error}</div>}
        </div>
        <div className="modal-foot">
          {run && run.input_tokens > 0 && <span className="small muted">{run.model} · {(run.input_tokens + run.output_tokens).toLocaleString()} tokens</span>}
          <span className="spacer" />
          <button onClick={onClose}>Cancel</button>
          <button className="primary" disabled={saving || !drafts.some((d) => d.keep)} onClick={create}>
            Create {drafts.filter((d) => d.keep).length} condition(s)
          </button>
        </div>
      </div>
    </div>
  );
}
