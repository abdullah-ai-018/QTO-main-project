"use client";

import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import { api, downloadFile } from "@/lib/api";
import type { TrainingStats } from "@/lib/types";

/** Phase 4: how much wall training data this project has, and a download of image + mask pairs. */
export default function TrainingData({ projectId }: { projectId: string }) {
  const [stats, setStats] = useState<TrainingStats | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<TrainingStats>(`/projects/${projectId}/training/stats`).then(setStats).catch((e) => setError(e.message));
  }, [projectId]);

  async function download(completeOnly: boolean) {
    setBusy(true);
    setError("");
    try {
      await downloadFile(`/projects/${projectId}/training/export.zip?complete_only=${completeOnly}`, "training.zip");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" style={{ marginTop: 20 }}>
      <div className="panel-head">
        <div>
          <h2 style={{ margin: 0 }}>Wall training data</h2>
          <div className="xs muted" style={{ marginTop: 2, maxWidth: "70ch" }}>
            Saved from your wall reviews: walls you kept, ones you skipped, and walls drawn by hand on sheets marked
            complete. Kept for training an in-house wall model later.
          </div>
        </div>
        <span className="spacer" />
        <button disabled={busy || !stats?.sheets_complete} onClick={() => download(true)}>Complete sheets only</button>
        <button disabled={busy || !stats?.sheets_labeled} onClick={() => download(false)}>
          <Icon name="download" size={15} />{busy ? "Preparing..." : "Download all"}
        </button>
      </div>
      {error && <div className="error" style={{ padding: "0 16px" }}>{error}</div>}
      {stats && (
        <div className="stat-row" style={{ margin: 16 }}>
          <div className="stat"><div className="v">{stats.sheets_labeled}</div><div className="l">Sheets with labels</div></div>
          <div className="stat"><div className="v">{stats.sheets_complete}</div><div className="l">Sheets complete</div></div>
          <div className="stat"><div className="v">{stats.walls}</div><div className="l">Walls kept</div></div>
          <div className="stat"><div className="v">{stats.not_walls}</div><div className="l">Skipped, not a wall</div></div>
          <div className="stat"><div className="v">{stats.manual_walls}</div><div className="l">Missed, drawn by hand</div></div>
        </div>
      )}
    </section>
  );
}
