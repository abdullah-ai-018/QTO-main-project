"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { formatFeet } from "@/lib/geometry";
import type { Sheet } from "@/lib/types";

type What = "walls" | "rooms" | "doors";
const WHAT: { key: What; label: string; kind: string }[] = [
  { key: "walls", label: "Walls", kind: "wall_detect" },
  { key: "rooms", label: "Rooms", kind: "room_detect" },
  { key: "doors", label: "Doors", kind: "door_detect" },
];
type Status = { sheet_id: string; kind: string; status: string; error: string | null; count: number; lf: number };
const ACTIVE = new Set(["queued", "running"]);

function cell(st: Status | undefined, what: What): { text: string; cls?: string } {
  if (!st) return { text: "" };
  if (st.status === "queued") return { text: "Waiting", cls: "muted" };
  if (st.status === "running") return { text: "Finding...", cls: "muted" };
  if (st.status === "failed") return { text: st.error || "Failed", cls: "error" };
  const found = st.count ? (what === "walls" ? `${st.count} · ${formatFeet(st.lf)}` : String(st.count)) : "None";
  if (st.status === "applied") return { text: `${found} · added`, cls: "muted" };
  if (st.status === "dismissed") return { text: `${found} · discarded`, cls: "muted" };
  return { text: found };
}

/** Queue walls, rooms and doors detection on many floor plans. The server's worker does the work, so it
 *  keeps going with this page closed; each sheet is then reviewed on its own page. */
export default function BatchTakeoff({ projectId, plans }: { projectId: string; plans: Sheet[] }) {
  const scaled = plans.filter((s) => s.pixels_per_foot);
  const [skipped, setSkipped] = useState<Set<string>>(new Set()); // default: every scaled plan, also ones scaled later
  const [what, setWhat] = useState<Set<What>>(() => new Set(WHAT.map((w) => w.key)));
  const [status, setStatus] = useState<Status[]>([]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(() => api<Status[]>(`/projects/${projectId}/detect-status`).then(setStatus).catch(() => {}),
    [projectId]);
  useEffect(() => { load(); }, [load]);
  const active = status.filter((s) => ACTIVE.has(s.status)).length;
  // Poll while the worker has jobs from this project.
  useEffect(() => {
    if (!active) return;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [active, load]);

  if (!plans.length) return null;
  const toggle = <T,>(set: Set<T>, v: T) => { const n = new Set(set); if (n.has(v)) n.delete(v); else n.add(v); return n; };
  const chosen = scaled.filter((s) => !skipped.has(s.id));
  const kinds = WHAT.filter((w) => what.has(w.key));
  const of = (sheetId: string, kind: string) => status.find((s) => s.sheet_id === sheetId && s.kind === kind);
  const hasResults = (sheetId: string) => WHAT.some((w) => of(sheetId, w.kind)?.status === "done");

  async function run() {
    setSending(true);
    setError("");
    try {
      await api(`/projects/${projectId}/detect-batch`, {
        body: { sheet_ids: chosen.map((s) => s.id), kinds: kinds.map((w) => w.key) },
      });
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSending(false);
    }
  }

  const waiting = status.filter((s) => ACTIVE.has(s.status) && plans.some((p) => p.id === s.sheet_id)).length;
  return (
    <details className="card" style={{ marginBottom: 16 }} open={waiting > 0 || undefined}>
      <summary style={{ cursor: "pointer" }}>
        <strong>Find walls, rooms and doors on many sheets</strong>
        <span className="small muted"> · {waiting ? `${waiting} job${waiting === 1 ? "" : "s"} running` : `${scaled.length} of ${plans.length} floor plans have a scale`}</span>
      </summary>
      <p className="small muted" style={{ margin: "8px 0" }}>
        The server works through every sheet you pick, so you can close this page and come back. Nothing is
        added to the takeoff yet: open each sheet to review what was found and accept it.
      </p>
      <div className="row small" style={{ gap: 16, flexWrap: "wrap", marginBottom: 8 }}>
        {WHAT.map((w) => (
          <label key={w.key} className="row" style={{ gap: 6 }}>
            <input type="checkbox" id={`batch-${w.key}`} checked={what.has(w.key)}
              onChange={() => setWhat((x) => toggle(x, w.key))} />
            {w.label}
          </label>
        ))}
      </div>
      <table className="list" style={{ marginBottom: 10 }}>
        <thead>
          <tr><th style={{ width: 32 }} /><th>Sheet</th>{WHAT.map((w) => <th key={w.key}>{w.label}</th>)}<th /></tr>
        </thead>
        <tbody>
          {plans.map((s) => (
            <tr key={s.id}>
              <td>
                <input type="checkbox" id={`batch-sheet-${s.id}`} aria-label={`Include ${s.number}`}
                  checked={!skipped.has(s.id) && !!s.pixels_per_foot} disabled={!s.pixels_per_foot}
                  onChange={() => setSkipped((x) => toggle(x, s.id))} />
              </td>
              <td>
                <strong>{s.number || "Untitled"}</strong> <span className="small muted">{s.title}</span>
                {!s.pixels_per_foot && <span className="badge bad" style={{ marginLeft: 6 }}>No scale</span>}
              </td>
              {WHAT.map((w) => {
                const c = cell(of(s.id, w.kind), w.key);
                return <td key={w.key} className={`small num ${c.cls || ""}`}>{c.text}</td>;
              })}
              <td className="num">
                {hasResults(s.id) && <Link href={`/projects/${projectId}/sheets/${s.id}`} className="small">Review</Link>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
        <button className="primary" disabled={sending || !chosen.length || !kinds.length} onClick={run}>
          {sending ? "Sending..." : `Find on ${chosen.length} sheet${chosen.length === 1 ? "" : "s"}`}
        </button>
        <span className="small muted" role="status">
          {waiting ? `Working: ${waiting} job${waiting === 1 ? "" : "s"} left. You can leave this page.` : ""}
        </span>
        {error && <span className="small error" role="alert">{error}</span>}
      </div>
    </details>
  );
}
