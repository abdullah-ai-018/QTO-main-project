"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import AppShell from "@/components/layout/AppShell";
import { api, useApiImage } from "@/lib/api";
import { sheetHref } from "@/lib/routes";
import { useJobTrade } from "@/lib/trades";
import { formatFeet } from "@/lib/geometry";
import type { Classification, Point, Sheet } from "@/lib/types";

type Region = { box: [number, number, number, number]; added_px: number; removed_px: number };
type Result = {
  regions: Region[]; inliers: number; scale: number; changed_pct: number;
  affected: { id: string; classification_id: string; kind: string; quantity: number | null; at: Point }[];
};

/** "A-101 FIRST FLOOR PLAN", plus "version 2" when the set holds that sheet number more than once. */
function label(s: Sheet, all: Sheet[]) {
  const same = all.filter((x) => x.number && x.number === s.number);
  const v = same.length > 1 ? ` · version ${same.indexOf(s) + 1}` : "";
  return `${s.number || "Untitled"} ${s.title}`.trim() + v;
}

/** Old vs new version of a drawing: removed linework red, added green, unchanged grey. */
export default function ComparePage() {
  const ready = true;
  const { id } = useParams<{ id: string }>();
  const { trade } = useJobTrade(id);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [classes, setClasses] = useState<Classification[]>([]);
  const [oldId, setOldId] = useState("");
  const [newId, setNewId] = useState("");
  const [res, setRes] = useState<Result | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [zoom, setZoom] = useState(0.25);
  const [natural, setNatural] = useState(0); // overlay width in sheet pixels
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!ready) return;
    Promise.all([api<Sheet[]>(`/projects/${id}/sheets`), api<Classification[]>(`/projects/${id}/classifications?trade=${trade}`)])
      .then(([all, cs]) => {
        setSheets(all);
        setClasses(cs);
        const old = new URLSearchParams(window.location.search).get("old") || "";
        const o = all.find((s) => s.id === old);
        setOldId(old);
        // A revision usually has the same sheet number; take the latest other copy.
        const twin = o && [...all].reverse().find((s) => s.id !== o.id && s.number && s.number === o.number);
        if (twin) setNewId(twin.id);
      })
      .catch((e) => setError(e.message));
  }, [ready, id, trade]);

  const image = useApiImage(res ? `/sheets/${oldId}/compare/${newId}/image` : null);

  async function run() {
    setBusy(true);
    setError("");
    setRes(null);
    try {
      setRes(await api<Result>(`/sheets/${oldId}/compare/${newId}`));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function showRegion(r: Region) {
    const z = Math.max(zoom, 0.6);
    setZoom(z);
    requestAnimationFrame(() => {
      const el = box.current;
      if (!el) return;
      el.scrollTo({ left: ((r.box[0] + r.box[2]) / 2) * z - el.clientWidth / 2,
                    top: ((r.box[1] + r.box[3]) / 2) * z - el.clientHeight / 2, behavior: "smooth" });
    });
  }

  const cls = (cid: string) => classes.find((c) => c.id === cid);
  const unit = (k: string) => (k === "linear" ? "LF" : k === "area" ? "SF" : "EA");

  return (
    <AppShell>
      <main className="page">
        <div className="crumbs"><Link href="/projects">Projects</Link> / <Link href={`/projects/${id}`}>Project</Link></div>
        <div className="page-head"><h1>Compare revisions</h1></div>
        <div className="card row" style={{ gap: 12, flexWrap: "wrap", alignItems: "end", marginBottom: 16 }}>
          <label className="field" style={{ flex: "1 1 240px" }}>
            Old sheet (your takeoff is on this one)
            <select id="old-sheet" value={oldId} onChange={(e) => { setOldId(e.target.value); setRes(null); }}>
              <option value="">Pick a sheet...</option>
              {sheets.map((s) => <option key={s.id} value={s.id}>{label(s, sheets)}</option>)}
            </select>
          </label>
          <label className="field" style={{ flex: "1 1 240px" }}>
            New sheet (the revision)
            <select id="new-sheet" value={newId} onChange={(e) => { setNewId(e.target.value); setRes(null); }}>
              <option value="">Pick a sheet...</option>
              {sheets.filter((s) => s.id !== oldId).map((s) => <option key={s.id} value={s.id}>{label(s, sheets)}</option>)}
            </select>
          </label>
          <button className="primary" disabled={!oldId || !newId || busy} onClick={run}>{busy ? "Comparing..." : "Compare"}</button>
        </div>
        {error && <div className="error" role="alert">{error}</div>}
        {!res && !error && <p className="muted small">Upload the revised drawings to this project, then pick the old and new sheet. Lines are matched up automatically, even if the revision was printed at another size.</p>}

        {res && (
          <div className="row" style={{ gap: 16, alignItems: "start", flexWrap: "wrap" }}>
            <div style={{ flex: "3 1 520px", minWidth: 0 }}>
              <div className="row small" style={{ gap: 14, marginBottom: 8, flexWrap: "wrap" }}>
                <span><span className="swatch" style={{ background: "#dc2626" }} /> Removed</span>
                <span><span className="swatch" style={{ background: "#16a34a" }} /> Added</span>
                <span><span className="swatch" style={{ background: "#bebebe" }} /> Unchanged</span>
                <span className="spacer" />
                <button onClick={() => setZoom((z) => Math.max(0.1, z / 1.5))} aria-label="Zoom out">−</button>
                <span className="num">{Math.round(zoom * 100)}%</span>
                <button onClick={() => setZoom((z) => Math.min(2, z * 1.5))} aria-label="Zoom in">+</button>
              </div>
              <div ref={box} className="card" style={{ padding: 0, overflow: "auto", height: "70vh" }}>
                {image ? <img src={image} alt="Old and new sheet overlaid" onLoad={(e) => setNatural(e.currentTarget.naturalWidth)}
                  style={{ width: natural ? natural * zoom : "100%", maxWidth: "none", display: "block" }} />
                  : <p className="muted small" style={{ padding: 16 }}>Loading the overlay...</p>}
              </div>
            </div>
            <aside className="card" style={{ flex: "1 1 260px", minWidth: 0 }}>
              <h3 style={{ marginTop: 0 }}>{res.regions.length ? `${res.regions.length} changed area${res.regions.length === 1 ? "" : "s"}` : "No changes found"}</h3>
              {res.changed_pct > 50 && (
                <p className="small" role="alert" style={{ color: "var(--warn)" }}>
                  Most of the linework differs. These look like two different drawings rather than two versions of one.
                </p>
              )}
              <p className="small muted">{res.changed_pct}% of the linework changed. Lined up on {res.inliers} matching points{Math.abs(res.scale - 1) > 0.005 ? `, revision printed at ${Math.round(100 / res.scale)}% size` : ""}.</p>
              {res.affected.length > 0 && (
                <>
                  <strong className="small">Takeoff in changed areas ({res.affected.length})</strong>
                  <p className="small muted" style={{ margin: "2px 0 6px" }}>Check these on the old sheet and redo them if the change touches them.</p>
                  {res.affected.slice(0, 50).map((a) => (
                    <div key={a.id} className="row small" style={{ borderTop: "1px solid var(--rule)", padding: "4px 0", gap: 6 }}>
                      <span className="swatch" style={{ background: cls(a.classification_id)?.color || "#6b7280" }} />
                      <span style={{ flex: 1, minWidth: 0 }}>{cls(a.classification_id)?.name || a.kind}
                        {a.quantity != null && <span className="muted"> · {a.kind === "linear" ? formatFeet(a.quantity) : `${Math.round(a.quantity)} ${unit(a.kind)}`}</span>}</span>
                      <Link href={`${sheetHref(id, oldId, trade)}?at=${Math.round(a.at[0])},${Math.round(a.at[1])}`}>Open</Link>
                    </div>
                  ))}
                </>
              )}
              {res.regions.length > 0 && <strong className="small" style={{ display: "block", marginTop: 10 }}>Changed areas, biggest first</strong>}
              {res.regions.slice(0, 40).map((r, i) => (
                <div key={i} className="row small" style={{ borderTop: "1px solid var(--rule)", padding: "4px 0", gap: 6 }}>
                  <span style={{ flex: 1 }}>
                    {r.added_px > 0 && <span style={{ color: "#16a34a" }}>+ added </span>}
                    {r.removed_px > 0 && <span style={{ color: "#dc2626" }}>− removed</span>}
                  </span>
                  <button onClick={() => showRegion(r)}>Show</button>
                </div>
              ))}
            </aside>
          </div>
        )}
      </main>
    </AppShell>
  );
}
