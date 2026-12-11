"use client";

import { useCallback, useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import { api } from "@/lib/api";
import type { OpenQuestion } from "@/lib/types";
import "./calculators.css";

/** What the system could not settle on this project, one card each, with the answers it can offer as buttons.
 *  The list is rebuilt by the server from the real state, so an answered question disappears by itself. */
export default function Questions({ projectId, open, onClose, onOpenPlan, onCount }: {
  projectId: string; open: boolean; onClose: () => void; onOpenPlan: (sheetId: string) => void; onCount: (n: number) => void;
}) {
  const [list, setList] = useState<OpenQuestion[] | null>(null);
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [error, setError] = useState("");

  const load = useCallback(() => {
    api<OpenQuestion[]>(`/projects/${projectId}/open-questions`)
      .then((rows) => { setList(rows); onCount(rows.length); setError(""); })
      .catch((e) => setError(e instanceof Error ? e.message : "Could not load the questions."));
  }, [projectId, onCount]);

  useEffect(() => { if (open) load(); }, [open, load]);

  const answer = async (q: OpenQuestion, value: Record<string, unknown>) => {
    try {
      await api(`/open-questions/${q.id}/resolve`, { method: "POST", body: { value } });
      window.location.reload(); // quantities changed on the server; every panel reads them fresh
    } catch (e) { setError(e instanceof Error ? e.message : "Could not save the answer."); }
  };
  const dismiss = async (q: OpenQuestion) => {
    try { await api(`/open-questions/${q.id}/dismiss`, { method: "POST" }); load(); }
    catch (e) { setError(e instanceof Error ? e.message : "Could not dismiss."); }
  };

  if (!open) return null;
  return (
    <aside className="calc-panel" aria-label="Open questions">
      <header><strong>Open questions</strong><button type="button" onClick={onClose} aria-label="Close"><Icon name="close" size={14} /></button></header>
      {error && <p className="calc-note" role="alert">{error}</p>}
      <div className="calc-list">
        {list === null && !error && <p className="calc-note">Checking the project…</p>}
        {list?.length === 0 && <p className="calc-note">Nothing is waiting for you. Every wall has what it needs.</p>}
        {list?.map((q) => (
          <div key={q.id} className="calc-card">
            <p>{q.prompt}</p>
            <div className="calc-acts">
              {q.options.map((o) => <button key={o.label} type="button" onClick={() => answer(q, o.value)}>{o.label}</button>)}
              {q.kind === "height_missing" && (
                <>
                  <input inputMode="decimal" placeholder="Height in feet" value={typed[q.id] ?? ""} onChange={(e) => setTyped({ ...typed, [q.id]: e.target.value })} aria-label="Wall height in feet" />
                  <button type="button" disabled={!(parseFloat(typed[q.id] ?? "") > 0)} onClick={() => answer(q, { height_ft: parseFloat(typed[q.id]) })}>Save</button>
                </>
              )}
              {q.sheet_id && (q.kind === "wall_input" || q.kind === "scale_unverified") && <button type="button" onClick={() => { onOpenPlan(q.sheet_id as string); onClose(); }}>Open the plan</button>}
              <button type="button" className="calc-quiet" onClick={() => dismiss(q)}>Not needed</button>
            </div>
          </div>
        ))}
      </div>
    </aside>
  );
}
