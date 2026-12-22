"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { usePopup } from "@/lib/popup";
import { useTradeCatalogue } from "@/lib/trades";
import type { Project } from "@/lib/types";
import "./project-trades.css";

interface Props {
  projectId: string;
  /** The trades the job is bid on now. */
  current: string[];
  onClose: () => void;
  /** The job's trades were saved; the project page reloads its picker and its sheet list. */
  onSaved: (trades: string[]) => void;
}

/**
 * Change which trades a job is bid on, after it has started.
 *
 * Taking a trade off only stops the job offering it: every condition and every measured piece stays in the database
 * and comes back if the trade is added again. That is said on the screen, because an estimator who thinks a tick box
 * deletes their afternoon's work will not use it.
 */
export default function ProjectTrades({ projectId, current, onClose, onSaved }: Props) {
  const { trades: catalogue, loading } = useTradeCatalogue();
  const [picked, setPicked] = useState<string[]>(current);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const box = usePopup<HTMLDivElement>(() => { if (!busy) onClose(); });

  const toggle = (key: string) =>
    setPicked((on) => (on.includes(key) ? on.filter((k) => k !== key) : [...on, key]));

  const dropped = current.filter((k) => !picked.includes(k));
  const added = picked.filter((k) => !current.includes(k));
  const labelOf = (key: string) => catalogue.find((t) => t.key === key)?.label || key;

  async function save() {
    setBusy(true);
    setError("");
    try {
      const saved = await api<Project>(`/projects/${projectId}`, { method: "PATCH", body: { trades: picked } });
      onSaved(saved.trades);
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="pt-modal" role="dialog" aria-modal="true" aria-label="Trades on this job">
      <div className="pt-sheet" ref={box} tabIndex={-1}>
        <h2>Trades on this job</h2>
        <p className="pt-why">Only these are offered inside the job, and only their processing is waited for.</p>

        {loading ? <p className="pt-why">Loading…</p> : (
          <div className="pt-list">
            {catalogue.map((t) => {
              const on = picked.includes(t.key);
              const planned = t.status === "planned";
              return (
                <label key={t.key} className={`pt-row${on ? " on" : ""}`}>
                  <input type="checkbox" checked={on} onChange={() => toggle(t.key)} />
                  <span className="pt-name">{t.label}</span>
                  {planned && <small>not built yet</small>}
                </label>
              );
            })}
          </div>
        )}

        {!picked.length && <p className="pt-note">A job needs at least one trade.</p>}
        {added.length > 0 && (
          <p className="pt-note">Adding {added.map(labelOf).join(" and ")}: any analysis it needs starts on the PDFs already here.</p>
        )}
        {dropped.length > 0 && (
          <p className="pt-note">Removing {dropped.map(labelOf).join(" and ")} only hides it. Nothing measured is
            deleted, and it all comes back if you tick it again.</p>
        )}
        {error && <div className="pt-error" role="alert">{error}</div>}

        <footer>
          <button type="button" className="ghost" onClick={onClose} disabled={busy}>Cancel</button>
          <button type="button" className="primary" onClick={save} disabled={busy || !picked.length}>{busy ? "Saving…" : "Save"}</button>
        </footer>
      </div>
    </div>
  );
}
