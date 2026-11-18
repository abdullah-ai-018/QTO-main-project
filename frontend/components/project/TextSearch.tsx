"use client";

import Link from "next/link";
import { useState } from "react";
import Icon from "@/components/layout/Icon";
import { api } from "@/lib/api";

type Hit = { sheet_id: string; number: string; title: string; text: string; box: [number, number, number, number] };

/** Find wall tags, notes and room names on every sheet; a hit opens the sheet at that spot. */
export default function TextSearch({ projectId }: { projectId: string }) {
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<Hit[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function find(e: React.FormEvent) {
    e.preventDefault();
    if (q.trim().length < 2) return;
    setBusy(true);
    setError("");
    try {
      setHits(await api<Hit[]>(`/projects/${projectId}/search?q=${encodeURIComponent(q.trim())}`));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const bySheet = new Map<string, Hit[]>();
  hits?.forEach((h) => bySheet.set(h.sheet_id, [...(bySheet.get(h.sheet_id) || []), h]));

  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <form onSubmit={find} className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <strong style={{ marginRight: 4 }}>Find text on sheets</strong>
        <div className="search" style={{ flex: "1 1 220px" }}>
          <Icon name="search" size={15} />
          <input id="text-search" placeholder="Wall tag, note or room name, e.g. A1 or 1 HR" value={q}
            onChange={(e) => setQ(e.target.value)} aria-label="Text to find on the sheets" />
        </div>
        <button type="submit" disabled={busy || q.trim().length < 2}>{busy ? "Searching..." : "Find"}</button>
      </form>
      {error && <div className="small error" role="alert" style={{ marginTop: 8 }}>{error}</div>}
      {hits && (
        <div className="small" style={{ marginTop: 10 }} role="status">
          {hits.length === 0 ? (
            <span className="muted">Not found on any sheet. Scanned sheets are searchable once their text has been read.</span>
          ) : (
            <>
              <div className="muted" style={{ marginBottom: 6 }}>
                {hits.length >= 300 ? "300+" : hits.length} found on {bySheet.size} sheet{bySheet.size === 1 ? "" : "s"}
              </div>
              {[...bySheet.values()].map((hs) => (
                <div key={hs[0].sheet_id} style={{ borderTop: "1px solid var(--rule)", padding: "6px 0" }}>
                  <strong>{hs[0].number || "Untitled"}</strong> <span className="muted">{hs[0].title}</span>
                  <div className="row" style={{ gap: 6, flexWrap: "wrap", marginTop: 4 }}>
                    {hs.slice(0, 30).map((h, i) => {
                      const [x0, y0, x1, y1] = h.box;
                      return (
                        <Link key={i} className="badge" title="Open the sheet here"
                          href={`/projects/${projectId}/sheets/${h.sheet_id}?at=${Math.round((x0 + x1) / 2)},${Math.round((y0 + y1) / 2)}`}>
                          {h.text.length > 60 ? `${h.text.slice(0, 59)}…` : h.text}
                        </Link>
                      );
                    })}
                    {hs.length > 30 && <span className="muted">and {hs.length - 30} more</span>}
                  </div>
                </div>
              ))}
            </>
          )}
        </div>
      )}
    </div>
  );
}
