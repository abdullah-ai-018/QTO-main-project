"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Tool, WallOverlay } from "@/components/viewer/Viewer";
import Icon, { type IconName } from "@/components/layout/Icon";
import ProofPanel from "@/components/viewer/ProofPanel";
import WallReview, { needsWallReview } from "@/components/viewer/WallReview";
import { api, useAuthedImage, useRequireAuth } from "@/lib/api";
import { formatQty, parseFeet, SCALE_PRESETS } from "@/lib/geometry";
import type { Classification, Kind, Point, Sheet, TakeoffItem, WallReviewAction, WallWorkflow, WorkflowWall } from "@/lib/types";

const Viewer = dynamic(() => import("@/components/viewer/Viewer"), { ssr: false });

const TOOLS: { id: Tool; label: string; key: string; icon: IconName; group: "nav" | "measure" | "scale"; hint: string }[] = [
  { id: "select", label: "Select", key: "v", icon: "select", group: "nav", hint: "Select, move corners, delete" },
  { id: "pan", label: "Pan", key: "h", icon: "pan", group: "nav", hint: "Move around the sheet" },
  { id: "linear", label: "Wall", key: "l", icon: "wall", group: "measure", hint: "Measure a wall run" },
  { id: "area", label: "Area", key: "a", icon: "area", group: "measure", hint: "Measure a ceiling or area" },
  { id: "count", label: "Count", key: "c", icon: "count", group: "measure", hint: "Count items manually" },
  { id: "cutout", label: "Cutout", key: "x", icon: "cutout", group: "measure", hint: "Cut a hole out of the selected area" },
  { id: "calibrate", label: "Calibrate", key: "k", icon: "calibrate", group: "scale", hint: "Set the scale from a known length" },
];

/** One undoable step. Deletes are soft on the server, so undo restores the same item with its proof. */
interface Op {
  label: string;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
}
type Snapshot = { points: Point[]; holes: Point[][]; classification_id: string };
const snap = (it: TakeoffItem): Snapshot => ({ points: it.points, holes: it.holes || [], classification_id: it.classification_id });

const isDrawTool = (t: Tool): t is Kind => t === "linear" || t === "area" || t === "count";

export default function SheetViewerPage() {
  const { id: projectId, sheetId } = useParams<{ id: string; sheetId: string }>();
  return <SheetWorkspace key={sheetId} projectId={projectId} sheetId={sheetId} />;
}

function SheetWorkspace({ projectId, sheetId }: { projectId: string; sheetId: string }) {
  const ready = useRequireAuth();
  const [sheet, setSheet] = useState<Sheet | null>(null);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [classes, setClasses] = useState<Classification[]>([]);
  const [items, setItems] = useState<TakeoffItem[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [tool, setTool] = useState<Tool>("select");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [fitSignal, setFitSignal] = useState(0);
  const [error, setError] = useState("");
  const [marker, setMarker] = useState<Point | null>(null);
  const [sideTab, setSideTab] = useState<"walls" | "conditions" | "items">("walls");
  const [workflow, setWorkflow] = useState<WallWorkflow | null>(null);
  const [workflowLoadError, setWorkflowLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [selectedWallId, setSelectedWallId] = useState<string | null>(null);
  const [focusWall, setFocusWall] = useState<{ at: Point } | null>(null);
  const [showDetections, setShowDetections] = useState(true);
  const [showAnnotations, setShowAnnotations] = useState(true);
  const workflowPath = `/sheets/${sheetId}/wall-workflow`;

  // ---------- undo / redo ----------
  const undoStack = useRef<Op[]>([]);
  const redoStack = useRef<Op[]>([]);
  const historyBusy = useRef(false);
  const [, setHistVer] = useState(0);
  const bump = () => setHistVer((n) => n + 1);
  const record = (op: Op) => {
    undoStack.current.push(op);
    if (undoStack.current.length > 100) undoStack.current.shift();
    redoStack.current = [];
    bump();
  };
  const byOrder = (xs: TakeoffItem[]) => [...xs].sort((a, b) => a.created_at.localeCompare(b.created_at));
  const removeItems = async (ids: string[]) => {
    await Promise.all(ids.map((id) => api(`/items/${id}`, { method: "DELETE" })));
    setItems((xs) => xs.filter((x) => !ids.includes(x.id)));
    setSelectedId((sel) => (sel && ids.includes(sel) ? null : sel));
  };
  const restoreItems = async (ids: string[]) => {
    const back = await Promise.all(ids.map((id) => api<TakeoffItem>(`/items/${id}/restore`, { method: "POST" })));
    setItems((xs) => byOrder([...xs.filter((x) => !ids.includes(x.id)), ...back]));
  };
  const patchItem = async (id: string, body: Partial<Snapshot>) => {
    const it = await api<TakeoffItem>(`/items/${id}`, { method: "PATCH", body });
    setItems((xs) => xs.map((x) => (x.id === id ? it : x)));
    return it;
  };
  const recordCreate = (label: string, created: TakeoffItem[]) => {
    const ids = created.map((c) => c.id);
    if (ids.length) record({ label, undo: () => removeItems(ids), redo: () => restoreItems(ids) });
  };
  async function step(dir: "undo" | "redo") {
    if (historyBusy.current) return;
    const from = dir === "undo" ? undoStack.current : redoStack.current;
    const to = dir === "undo" ? redoStack.current : undoStack.current;
    const op = from.pop();
    if (!op) return;
    historyBusy.current = true;
    try {
      await (dir === "undo" ? op.undo() : op.redo());
      to.push(op);
    } catch (e) {
      setError(`${dir === "undo" ? "Undo" : "Redo"} failed: ${(e as Error).message}`);
      setItems(await api<TakeoffItem[]>(`/sheets/${sheetId}/items`));
    } finally {
      historyBusy.current = false;
      bump();
    }
  }
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = document.activeElement;
      if (el && ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName)) return;
      if (!(e.metaKey || e.ctrlKey)) return;
      const k = e.key.toLowerCase();
      if (k === "z") {
        e.preventDefault();
        step(e.shiftKey ? "redo" : "undo");
      } else if (k === "y") {
        e.preventDefault();
        step("redo");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }); // eslint-disable-line react-hooks/exhaustive-deps

  async function updateItem(id: string, patch: { points?: Point[]; holes?: Point[][]; classification_id?: string }) {
    const before = items.find((x) => x.id === id);
    if (!before) return;
    const prev = snap(before);
    setItems((xs) => xs.map((x) => (x.id === id ? { ...x, ...patch } : x)));  // show it now
    try {
      const after = snap(await patchItem(id, patch));
      const keys = Object.keys(patch) as (keyof Snapshot)[];
      const pick = (sn: Snapshot) => Object.fromEntries(keys.map((k) => [k, sn[k]])) as Partial<Snapshot>;
      record({ label: "edit", undo: async () => { await patchItem(id, pick(prev)); }, redo: async () => { await patchItem(id, pick(after)); } });
    } catch (e) {
      setError((e as Error).message);
      setItems((xs) => xs.map((x) => (x.id === id ? before : x)));
    }
  }

  async function cutout(points: Point[]) {
    const sel = items.find((x) => x.id === selectedId);
    if (!sel || sel.kind !== "area") {
      setError("Select an area first (Select tool), then press X and draw the cutout inside it.");
      return;
    }
    await updateItem(sel.id, { holes: [...(sel.holes || []), points] });
  }

  const imageUrl = useAuthedImage(sheet ? `/sheets/${sheet.id}/image` : null);
  const fetchWorkflow = useCallback(async () => {
    setWorkflowLoadError("");
    try {
      setWorkflow(await api<WallWorkflow>(workflowPath));
    } catch (reason) {
      setWorkflowLoadError((reason as Error).message);
    }
  }, [workflowPath]);

  useEffect(() => { if (ready) void fetchWorkflow(); }, [ready, fetchWorkflow]);

  useEffect(() => {
    if (!workflow || !sheet || workflow.sheet_id !== sheet.id || workflow.pixels_per_foot === undefined) return;
    const changed = workflow.pixels_per_foot !== sheet.pixels_per_foot;
    if (!changed && workflow.scale_verified === sheet.scale_verified) return;
    setSheet({
      ...sheet,
      pixels_per_foot: workflow.pixels_per_foot,
      scale_verified: workflow.scale_verified,
      scale_verification: workflow.scale_verification,
      scale_text: workflow.scale_verification?.label ?? sheet.scale_text,
      scale_source: workflow.scale_verification?.method === "automatic" ? "detected" : sheet.scale_source,
    });
    if (!changed) return;
    let current = true;
    api<TakeoffItem[]>(`/sheets/${sheet.id}/items`).then((items) => {
      if (current) setItems(items);
    }).catch((reason) => { if (current) setError((reason as Error).message); });
    return () => { current = false; };
    // Only server scale changes should trigger a quantity refresh.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sheet?.id, workflow?.sheet_id, workflow?.pixels_per_foot, workflow?.scale_verified, workflow?.scale_verification?.label]);

  const processing = workflow?.status === "queued" || workflow?.status === "running";
  useEffect(() => {
    if (!processing) return;
    let cancelled = false;
    let timer: number;
    const poll = async () => {
      try {
        const state = await api<WallWorkflow>(workflowPath);
        if (!cancelled) {
          setWorkflow(state);
          setWorkflowLoadError("");
          if (state.status !== "queued" && state.status !== "running") return;
        }
      } catch (reason) {
        if (!cancelled) setWorkflowLoadError((reason as Error).message);
      }
      if (!cancelled) timer = window.setTimeout(poll, 1800);
    };
    timer = window.setTimeout(poll, 1200);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [processing, workflowPath]);

  useEffect(() => {
    if (!ready) return;
    let current = true;
    Promise.all([
      api<Sheet>(`/sheets/${sheetId}`),
      api<Sheet[]>(`/projects/${projectId}/sheets`),
      api<Classification[]>(`/projects/${projectId}/classifications`),
      api<TakeoffItem[]>(`/sheets/${sheetId}/items`),
    ])
      .then(([s, all, cs, its]) => {
        if (!current) return;
        setSheet(s);
        setSheets(all);
        setClasses(cs);
        setItems(its);
        // Opened from a text search hit: ?at=x,y in sheet pixels.
        const at = new URLSearchParams(window.location.search).get("at")?.split(",").map(Number);
        if (at?.length === 2 && at.every(Number.isFinite)) setMarker([at[0], at[1]]);
      })
      .catch((e) => { if (current) setError(e.message); });
    return () => { current = false; };
  }, [ready, projectId, sheetId]);

  useEffect(() => setMarker(null), [selectedId]);

  async function runWallAction(path: string, body?: { action: WallReviewAction; tag?: string }) {
    setBusy(true);
    setError("");
    try {
      setWorkflow(await api<WallWorkflow>(path, { method: "POST", body }));
      setWorkflowLoadError("");
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const selectWall = (id: string | null) => {
    setSelectedWallId(id);
    if (id) {
      setSelectedId(null);
      setSideTab("walls");
      setTool("select");
    }
  };

  function locateWall(wall: WorkflowWall) {
    selectWall(wall.id);
    const box = wall.detection_box;
    const path = wall.detection_paths[0] || wall.annotation?.boundaries[0];
    const at: Point | undefined = box ? [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2] : path?.[Math.floor(path.length / 2)];
    if (at) setFocusWall({ at });
  }

  const active = classes.find((c) => c.id === activeId) || null;

  const chooseTool = useCallback((t: Tool) => {
    if (t === "calibrate" && (busy || processing)) return;
    setTool(t);
    if (t !== "cutout") setSelectedId(null);
    if (t !== "select" && t !== "pan") setSelectedWallId(null);
    // Keep the active condition in step with the drawing tool.
    if (isDrawTool(t) && active?.kind !== t) {
      setActiveId(classes.find((c) => c.kind === t)?.id || null);
    }
  }, [active, busy, classes, processing]);

  const chooseClass = (c: Classification) => {
    setActiveId(c.id);
    setTool(c.kind);
    setSelectedId(null);
    setSelectedWallId(null);
  };

  // Tool keyboard shortcuts.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = document.activeElement;
      if (el && ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = TOOLS.find((x) => x.key === e.key.toLowerCase());
      if (t) chooseTool(t.id);
      if (e.key.toLowerCase() === "f") setFitSignal((n) => n + 1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [chooseTool]);

  async function createItem(points: Point[]) {
    if (!active || !sheet) return;
    try {
      const it = await api<TakeoffItem>(`/sheets/${sheet.id}/items`, {
        body: { classification_id: active.id, points },
      });
      setItems((xs) => [...xs, it]);
      recordCreate("draw", [it]);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function deleteItem(id: string) {
    setItems((xs) => xs.filter((x) => x.id !== id));
    setSelectedId(null);
    try {
      await api(`/items/${id}`, { method: "DELETE" });
      record({ label: "delete", undo: () => restoreItems([id]), redo: () => removeItems([id]) });
    } catch (e) {
      setError((e as Error).message);
      setItems(await api<TakeoffItem[]>(`/sheets/${sheetId}/items`));
    }
  }

  async function updateScale(values: Partial<Pick<Sheet, "pixels_per_foot" | "scale_text" | "scale_source">> = {}) {
    setBusy(true);
    setError("");
    try {
      const s = await api<Sheet>(`/sheets/${sheetId}`, {
        method: "PATCH",
        body: { ...values, scale_verified: true },
      });
      setSheet(s);
      setItems(await api<TakeoffItem[]>(`/sheets/${sheetId}/items`));
      await fetchWorkflow();
      return true;
    } catch (reason) {
      setError((reason as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function calibrate(pixelLength: number) {
    const answer = prompt("What is the real length of the line you drew?\nExamples: 10'  or  12'6\"  or  24.5");
    if (answer === null) return;
    const feet = parseFeet(answer);
    if (!feet) {
      setError(`Could not read "${answer}" as a length.`);
      return;
    }
    if (await updateScale({ pixels_per_foot: pixelLength / feet, scale_text: `Calibrated (${answer.trim()})`, scale_source: "calibrated" })) {
      setTool("select");
    }
  }

  const totals = useMemo(() => {
    const m = new Map<string, { q: number; n: number }>();
    for (const it of items) {
      const t = m.get(it.classification_id) || { q: 0, n: 0 };
      t.q += it.quantity || 0;
      t.n += 1;
      m.set(it.classification_id, t);
    }
    return m;
  }, [items]);

  const idx = sheets.findIndex((s) => s.id === sheetId);
  const prev = idx > 0 ? sheets[idx - 1] : null;
  const next = idx >= 0 && idx < sheets.length - 1 ? sheets[idx + 1] : null;
  const presetValue = sheet && sheet.scale_source !== "calibrated"
    ? SCALE_PRESETS.find((p) => sheet.pixels_per_foot && Math.abs(p.inchesPerFoot * sheet.dpi - sheet.pixels_per_foot) < 0.01)?.label || ""
    : "";

  const sel = items.find((it) => it.id === selectedId) || null;
  const canShowWalls = !!(workflow?.scale_verified && workflow.red_ready);
  const overlays = useMemo<WallOverlay[]>(() => {
    if (!workflow) return [];
    const colors = new Map(workflow.wall_types.map((type) => [type.tag, type.color]));
    return workflow.walls.map((wall) => ({
      id: wall.id,
      tag: wall.review_tag || wall.wall_type?.tag || wall.tag,
      color: (wall.review_tag && colors.get(wall.review_tag)) || wall.color || "#475569",
      box: wall.detection_box,
      kind: typeof wall.evidence === "object" && wall.evidence && typeof wall.evidence.kind === "string"
        ? wall.evidence.kind : undefined,
      detection: wall.detection_paths,
      boundaries: wall.annotation?.boundaries || [],
      flagged: needsWallReview(wall),
      removed: wall.review_status === "removed",
    }));
  }, [workflow]);
  const toolBtn = (t: (typeof TOOLS)[number]) => (
    <button key={t.id} className={`tool ${tool === t.id ? "on" : ""}`} onClick={() => chooseTool(t.id)}
      disabled={t.id === "calibrate" && (busy || processing)} title={`${t.hint} (${t.key.toUpperCase()})`} aria-pressed={tool === t.id}>
      <Icon name={t.icon} size={18} />{t.label}
    </button>
  );
  const scaleNote = !sheet?.scale_verified ? "unverified"
    : sheet.scale_verification?.method === "automatic" ? "auto-verified" : "verified";

  return (
    <div className="viewer-shell">
      <div className="viewer-toolbar" role="toolbar" aria-label="Takeoff tools">
        <div className="sheet-id">
          <Link href={`/projects/${projectId}`} className="btn ghost icon" title="Back to sheets" aria-label="Back to sheets" style={{ border: "none" }}>
            <Icon name="back" size={18} />
          </Link>
          <a className={`btn ghost icon ${prev ? "" : "disabled"}`} aria-disabled={!prev} style={{ border: "none", opacity: prev ? 1 : .35, pointerEvents: prev ? "auto" : "none" }}
            href={prev ? `/projects/${projectId}/sheets/${prev.id}` : undefined} title="Previous sheet" aria-label="Previous sheet"><Icon name="back" size={15} /></a>
          <strong>{sheet?.number}</strong>
          <span className="t" title={sheet?.title}>{sheet?.title}</span>
          <a className="btn ghost icon" style={{ border: "none", opacity: next ? 1 : .35, pointerEvents: next ? "auto" : "none" }}
            href={next ? `/projects/${projectId}/sheets/${next.id}` : undefined} title="Next sheet" aria-label="Next sheet"><Icon name="next" size={15} /></a>
          <Link className="btn ghost small" href={`/projects/${projectId}/compare?old=${sheetId}`} title="Compare this sheet with a revised version">Compare</Link>
        </div>
        <div className="tgroup">{TOOLS.filter((t) => t.group === "nav").map(toolBtn)}</div>
        <div className="tgroup">{TOOLS.filter((t) => t.group === "measure").map(toolBtn)}</div>
        <div className="tgroup">
          {TOOLS.filter((t) => t.group === "scale").map(toolBtn)}
          <select aria-label="Scale" value={presetValue} style={{ marginLeft: 4, width: 132 }} disabled={!sheet || busy || processing}
            onChange={(e) => {
              const p = SCALE_PRESETS.find((x) => x.label === e.target.value);
              if (p && sheet) void updateScale({ pixels_per_foot: sheet.dpi * p.inchesPerFoot, scale_text: p.label, scale_source: "preset" });
            }}>
            <option value="">{sheet?.pixels_per_foot ? sheet.scale_text || "Custom" : "Set scale..."}</option>
            {SCALE_PRESETS.map((p) => <option key={p.label} value={p.label}>{p.label}</option>)}
          </select>
        </div>
        <div className="tgroup">
          <button className="tool" disabled={!undoStack.current.length} onClick={() => step("undo")} title="Undo (Cmd/Ctrl+Z)">
            <Icon name="undo" size={18} />Undo
          </button>
          <button className="tool" disabled={!redoStack.current.length} onClick={() => step("redo")} title="Redo (Cmd/Ctrl+Shift+Z)">
            <Icon name="redo" size={18} />Redo
          </button>
        </div>
        <span className="spacer" />
      </div>

      <div className="viewer-body">
        <nav className="strip" aria-label="Select PDF page">
          {sheets.map((s) => (
            <StripThumb key={s.id} sheet={s} on={s.id === sheetId} href={`/projects/${projectId}/sheets/${s.id}`} />
          ))}
        </nav>

        {sheet ? (
          <Viewer
            imageUrl={imageUrl}
            width={sheet.width}
            height={sheet.height}
            ppf={sheet.pixels_per_foot}
            items={items}
            classifications={classes}
            active={active}
            tool={tool}
            selectedId={selectedId}
            onSelect={(id) => { setSelectedId(id); if (id) { setSelectedWallId(null); setSideTab("items"); } }}
            onCreate={createItem}
            onDelete={deleteItem}
            onCalibrate={calibrate}
            fitSignal={fitSignal}
            wallOverlays={overlays}
            showDetections={canShowWalls && showDetections}
            showAnnotations={canShowWalls && showAnnotations}
            selectedWallId={sideTab === "walls" ? selectedWallId : null}
            selectWall={sideTab === "walls" ? selectWall : undefined}
            focusWall={focusWall}
            marker={marker}
            onUpdate={updateItem}
            onCutout={cutout}
          />
        ) : (
          <div className="canvas-wrap" />
        )}

        {error && (
          <div className="toast-error" role="alert">
            <Icon name="alert" size={16} className="muted" />
            <span style={{ flex: 1 }}>{error}</span>
            <button className="ghost icon small" onClick={() => setError("")} aria-label="Dismiss"><Icon name="close" size={14} /></button>
          </div>
        )}

        <aside className="side" aria-label="Inspector">
            <div className="side-tabs" role="tablist">
              <button role="tab" aria-selected={sideTab === "walls"} className={sideTab === "walls" ? "active" : ""} onClick={() => setSideTab("walls")}>AI walls</button>
              <button role="tab" aria-selected={sideTab === "conditions"} className={sideTab === "conditions" ? "active" : ""} onClick={() => setSideTab("conditions")}>Conditions</button>
              <button role="tab" aria-selected={sideTab === "items"} className={sideTab === "items" ? "active" : ""} onClick={() => setSideTab("items")}>
                On this sheet <span className="xs faint">{items.length}</span>
              </button>
            </div>
            <div className="side-body">
              {sideTab === "walls" ? (<>
                {workflowLoadError && (
                  <div className="wall-review-callout wall-review-error" role="alert">
                    <span>{workflowLoadError}</span>
                    {!processing && <button className="small" onClick={fetchWorkflow}>Reload workflow</button>}
                  </div>
                )}
                {sheet && (workflow || !workflowLoadError) && (
                  <WallReview workflow={workflow} sheet={sheet} busy={busy} selected={selectedWallId}
                    showDetections={showDetections} showAnnotations={showAnnotations}
                    onDetections={setShowDetections} onAnnotations={setShowAnnotations}
                    onStart={() => runWallAction(workflowPath)} onVerifyScale={() => updateScale()}
                    onRescan={() => runWallAction(`${workflowPath}/rescan`)}
                    onCalibrate={() => chooseTool("calibrate")} onSelect={locateWall}
                    onReview={(wallId, action, tag) => runWallAction(`/sheets/${sheetId}/walls/${wallId}/review`, { action, tag })} />
                )}
              </>) : sideTab === "conditions" ? (<>
                {(["linear", "area", "count"] as Kind[]).map((kind) => {
                  const list = classes.filter((c) => c.kind === kind);
                  if (!list.length) return null;
                  return (
                    <div key={kind}>
                      <h3>{kind === "linear" ? "Wall types" : kind === "area" ? "Ceilings and areas" : "Counts"}</h3>
                      {list.map((c) => {
                        const t = totals.get(c.id);
                        return (
                          <button key={c.id} className={`cls-btn ${activeId === c.id ? "active" : ""}`} onClick={() => chooseClass(c)}
                            title={`Measure with ${c.name}`}>
                            <span className="swatch" style={{ background: c.color }} />
                            <span>{c.name}</span>
                            <span className="qty">{t ? formatQty(c.kind, sheet?.pixels_per_foot || c.kind === "count" ? t.q : null).split("  ")[0] : ""}</span>
                          </button>
                        );
                      })}
                    </div>
                  );
                })}
                <p className="xs muted" style={{ marginTop: 12 }}>
                  Pick a condition, then click on the sheet to measure. Edit types in <Link href={`/projects/${projectId}`}>Wall types &amp; conditions</Link>.
                </p>
                {sheet && (
                  <label className="check" style={{ marginTop: 16, paddingTop: 14, borderTop: "1px solid var(--rule)" }}
                    title="The sheet then becomes a full training example for the wall model.">
                    <input type="checkbox" checked={sheet.walls_complete} onChange={async (e) => {
                      try {
                        setSheet(await api<Sheet>(`/sheets/${sheet.id}`, { method: "PATCH", body: { walls_complete: e.target.checked } }));
                      } catch (err) {
                        setError((err as Error).message);
                      }
                    }} />
                    <span>Every wall on this sheet is taken off<br /><span className="xs muted">Saves it as training data</span></span>
                  </label>
                )}
              </>) : (<>
                {sel && (
                  <ProofPanel item={sel} cls={classes.find((c) => c.id === sel.classification_id)} onShowTag={setMarker}
                    onClearHoles={() => updateItem(sel.id, { holes: [] })} />
                )}
                {items.length === 0 && (
                  <div className="empty" style={{ padding: 24 }}>
                    <p style={{ margin: 0 }}>Nothing measured on this sheet yet. Pick a condition to draw a measurement.</p>
                  </div>
                )}
                {[...items].reverse().slice(0, 300).map((it) => {
                  const c = classes.find((x) => x.id === it.classification_id);
                  return (
                    <button key={it.id} className={`cls-btn ${selectedId === it.id ? "active" : ""}`}
                      onClick={() => { setTool("select"); setSelectedId(it.id); }}>
                      <span className="swatch" style={{ background: c?.color }} />
                      <span>{c?.name}{it.evidence?.room_name ? <span className="muted">, {it.evidence.room_name}</span> : null}</span>
                      <span className="qty">{formatQty(it.kind, it.quantity).split("  ")[0]}</span>
                    </button>
                  );
                })}
              </>)}
            </div>
        </aside>
      </div>

      <footer className="statusbar" aria-live="polite">
        <span>Scale <b>{sheet?.pixels_per_foot ? sheet.scale_text || "Custom" : "not set"}</b>
          {sheet && <span className={sheet.scale_verified ? "" : "warn"}> {sheet.pixels_per_foot ? `(${scaleNote})` : ""}</span>}</span>
        <span>Sheet <b>{idx + 1}</b> of {sheets.length}</span>
        <span><b>{items.length}</b> items</span>
        {sel && <span>Selected <b>{formatQty(sel.kind, sel.quantity).split("  ")[0]}</b></span>}
        <span className="spacer" />
        <span className="hint">Space + drag to pan, scroll to zoom, Shift for straight lines, Cmd/Ctrl+Z to undo</span>
      </footer>
    </div>
  );
}

function StripThumb({ sheet, on, href }: { sheet: Sheet; on: boolean; href: string }) {
  const url = useAuthedImage(`/sheets/${sheet.id}/thumbnail`);
  const ref = useRef<HTMLAnchorElement>(null);
  useEffect(() => { if (on) ref.current?.scrollIntoView({ block: "center" }); }, [on]);
  return (
    <a ref={ref} href={href} className={on ? "on" : ""} aria-current={on ? "page" : undefined} title={`${sheet.number} ${sheet.title}`}>
      {url ? <img src={url} alt="" /> : <span className="ph" />}
      <span className="lbl">{sheet.number}</span>
    </a>
  );
}
