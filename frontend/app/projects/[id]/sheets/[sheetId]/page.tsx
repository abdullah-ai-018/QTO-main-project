"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Tool, WallOverlay } from "@/components/viewer/Viewer";
import Icon from "@/components/layout/Icon";
import MenuBar, { type Menu } from "@/components/viewer/MenuBar";
import ToolRail, { ALL_TOOLS } from "@/components/viewer/ToolRail";
import HeightPanel from "@/components/viewer/HeightPanel";
import TagPicker from "@/components/viewer/TagPicker";
import MaterialsPopup from "@/components/viewer/MaterialsPopup";
import WallBuildPopup, { type BuildSave } from "@/components/viewer/WallBuildPopup";
import { needsWallReview } from "@/components/viewer/WallReview";
import { api, API_URL, useAuthedImage, useRequireAuth } from "@/lib/api";
import { formatQty, parseFeet, polylineLength, SCALE_PRESETS } from "@/lib/geometry";
import type { Classification, Kind, Point, Sheet, TakeoffItem, WallBuildReply, WallReviewAction, WallRunReply, WallTakeoff, WallWorkflow, WorkflowWall } from "@/lib/types";

const Viewer = dynamic(() => import("@/components/viewer/Viewer"), { ssr: false });

/** One undoable step. Deletes are soft on the server, so undo restores the same item with its proof. */
interface Op {
  label: string;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
}
type Snapshot = { points: Point[]; holes: Point[][]; classification_id: string };
const snap = (it: TakeoffItem): Snapshot => ({ points: it.points, holes: it.holes || [], classification_id: it.classification_id });

/** The kind of condition a drawing tool makes items of (the rectangle tool measures areas). */
const drawKind = (t: Tool): Kind | null => (t === "linear" || t === "area" || t === "count" ? t : t === "rect" ? "area" : null);
const FLOOR_NAME = "Floor";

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
  const [workflow, setWorkflow] = useState<WallWorkflow | null>(null);
  const [workflowLoadError, setWorkflowLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [takeoff, setTakeoff] = useState<WallTakeoff | null>(null);
  const [pendingRun, setPendingRun] = useState<Point[] | null>(null);
  const [buildFor, setBuildFor] = useState<string | null>(null); // a wall whose materials should be asked now
  const [buildClosed, setBuildClosed] = useState<string | null>(null);
  const [buildSide, setBuildSide] = useState<0 | 1>(0);
  const [showFor, setShowFor] = useState<string | null>(null); // a wall whose counted materials are shown (read only)
  const [wallMenu, setWallMenu] = useState<{ id: string; x: number; y: number } | null>(null);
  const [stageMenu, setStageMenu] = useState<{ x: number; y: number; at: Point } | null>(null);
  const [clipboard, setClipboard] = useState<string | null>(null);
  const [pasteStep, setPasteStep] = useState(0);
  const [zoomSignal, setZoomSignal] = useState<{ n: number; factor: number } | null>(null);
  const [fillAt, setFillAt] = useState<{ n: number; at: Point } | null>(null);
  const [notice, setNotice] = useState("");
  const [showSide, setShowSide] = useState(true);
  const [showStrip, setShowStrip] = useState(true);
  const [helpOpen, setHelpOpen] = useState(false);
  const [selectedWallId, setSelectedWallId] = useState<string | null>(null);
  const [focusWall, setFocusWall] = useState<{ at: Point } | null>(null);
  const showDetections = true;
  const showAnnotations = true;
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
      } else if (k === "c" && selectedId) {
        e.preventDefault();
        copySelected();
      } else if (k === "v" && clipboard) {
        e.preventDefault();
        void pasteItem();
      } else if (k === "d" && selectedId) {
        e.preventDefault();
        void pasteItem(selectedId);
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

  const say = (message: string) => {
    setNotice(message);
    window.setTimeout(() => setNotice((m) => (m === message ? "" : m)), 4500);
  };

  /** Copy and paste: the same wall type, shape and materials as a new item, a little way off (or where you right-clicked). */
  const copySelected = () => {
    if (!selectedId) return;
    setClipboard(selectedId);
    setPasteStep(0);
    say("Copied. Press Ctrl+V to paste it, or right-click where it should go.");
  };
  async function pasteItem(sourceId?: string, at?: Point) {
    const source = items.find((x) => x.id === (sourceId || clipboard));
    if (!source) return;
    const step = sourceId ? 1 : pasteStep + 1;
    const dx = at ? at[0] - source.points[0][0] : 30 * step;
    const dy = at ? at[1] - source.points[0][1] : 30 * step;
    try {
      const copy = await api<TakeoffItem>(`/items/${source.id}/duplicate`, { method: "POST", body: { dx, dy } });
      setItems((xs) => [...xs, copy]);
      setSelectedId(copy.id);
      setBuildClosed(copy.id);
      if (!sourceId) setPasteStep(step);
      recordCreate("paste", [copy]);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  /** Make the selected wall or area bigger or smaller about its middle. */
  async function resizeSelected(factor: number) {
    const target = items.find((x) => x.id === selectedId);
    if (!target || !isFinite(factor) || factor <= 0.05 || factor > 20) return;
    const all = target.points;
    const cx = all.reduce((t, p) => t + p[0], 0) / all.length;
    const cy = all.reduce((t, p) => t + p[1], 0) / all.length;
    const grow = (pts: Point[]) => pts.map((p) => [cx + (p[0] - cx) * factor, cy + (p[1] - cy) * factor] as Point);
    await updateItem(target.id, { points: grow(target.points), ...(target.holes?.length ? { holes: target.holes.map(grow) } : {}) });
  }
  function resizeTo() {
    const answer = window.prompt("Resize the selected wall or area to what percent of its size? (for example 120 = 20% bigger, 80 = 20% smaller)", "110");
    const percent = answer === null ? NaN : Number(answer.replace("%", "").trim());
    if (isFinite(percent)) void resizeSelected(percent / 100);
  }

  /** Fill floor: an area of its own "Floor" condition, light-coloured, made from the outline of a closed room. */
  async function createFloor(points: Point[]) {
    if (!sheet) return;
    try {
      let floor = classes.find((c) => c.kind === "area" && c.name === FLOOR_NAME);
      if (!floor) {
        floor = await api<Classification>(`/projects/${projectId}/classifications`, {
          body: { name: FLOOR_NAME, kind: "area", color: "#38bdf8", layers: 0, include_framing: false },
        });
        setClasses((cs) => [...cs, floor!]);
      }
      const made = await api<TakeoffItem>(`/sheets/${sheet.id}/items`, { body: { classification_id: floor.id, points } });
      setItems((xs) => [...xs, made]);
      recordCreate("fill floor", [made]);
      setTool("select");
      setSelectedId(made.id);
      setBuildClosed(made.id);
      say(made.quantity !== null ? `Floor filled: ${formatQty("area", made.quantity)}` : "Floor filled. Set the scale to see its area.");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function download(path: string, filename: string) {
    try {
      const reply = await fetch(`${API_URL}${path}`, { credentials: "include" });
      if (!reply.ok) throw new Error(`Export failed (${reply.status}).`);
      const url = URL.createObjectURL(await reply.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  // Everyone working on this project sees each other's work: this sheet is re-read every few seconds.
  const fromPoll = useRef(false);
  const lastLocal = useRef(0);
  const itemsKey = useRef("");
  useEffect(() => {
    if (fromPoll.current) fromPoll.current = false;
    else lastLocal.current = Date.now();
  }, [items]);
  useEffect(() => {
    if (!ready) return;
    const timer = window.setInterval(async () => {
      if (document.hidden || Date.now() - lastLocal.current < 5000 || historyBusy.current) return;
      try {
        const [fresh, cs] = await Promise.all([
          api<TakeoffItem[]>(`/sheets/${sheetId}/items`),
          api<Classification[]>(`/projects/${projectId}/classifications`),
        ]);
        const key = JSON.stringify(fresh.map((x) => [x.id, x.points, x.classification_id, x.evidence]));
        if (key === itemsKey.current) return;
        const first = itemsKey.current === "";
        itemsKey.current = key;
        if (first) return;
        fromPoll.current = true;
        setItems(fresh);
        setClasses(cs);
        say("A teammate changed this sheet. It is up to date.");
      } catch {
        /* the next round tries again */
      }
    }, 5000);
    return () => window.clearInterval(timer);
  }, [ready, sheetId, projectId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { itemsKey.current = JSON.stringify(items.map((x) => [x.id, x.points, x.classification_id, x.evidence])); }, [items]);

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

  /** Walls whose two sides carry different boards and are not double traced yet: shown with a red mark. */
  const doubleFlags = useMemo(() => new Set((takeoff?.rows || []).flatMap((r) => r.runs.filter((x) => x.needs_double).map((x) => x.id))), [takeoff]);

  const active = classes.find((c) => c.id === activeId) || null;

  const chooseTool = useCallback((t: Tool) => {
    if (t === "calibrate" && (busy || processing)) return;
    setTool(t);
    if (t !== "cutout") setSelectedId(null);
    if (t !== "select" && t !== "pan") setSelectedWallId(null);
    // Keep the active condition in step with the drawing tool.
    const kind = drawKind(t);
    if (kind && active?.kind !== kind) {
      setActiveId(classes.find((c) => c.kind === kind && c.name !== FLOOR_NAME)?.id || null);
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
      const t = ALL_TOOLS.find((x) => x.key === e.key.toLowerCase());
      if (t) chooseTool(t.id);
      if (e.key === "0") setFitSignal((n) => n + 1);
      if (e.key === "]") void resizeSelected(1.1);
      if (e.key === "[") void resizeSelected(1 / 1.1);
      if (e.key === "?") setHelpOpen(true);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }); // eslint-disable-line react-hooks/exhaustive-deps

  const fetchTakeoff = useCallback(async () => {
    try {
      setTakeoff(await api<WallTakeoff>(`/sheets/${sheetId}/wall-takeoff`));
    } catch {
      /* the running totals are extra: the sheet still works without them */
    }
  }, [sheetId]);

  // The totals follow every change: a wall traced, removed or undone, a new height, a new scale.
  useEffect(() => {
    if (ready) void fetchTakeoff();
  }, [ready, fetchTakeoff, items, sheet?.wall_height_ft, sheet?.pixels_per_foot]);

  async function saveWallRun(tag: string, color: string, custom?: { description: string }) {
    if (!pendingRun) return false;
    setError("");
    try {
      const reply = await api<WallRunReply>(`/sheets/${sheetId}/wall-runs`, { method: "POST", body: { tag, color, points: pendingRun, custom } });
      setItems((xs) => [...xs, reply.item]);
      setClasses((cs) => (cs.some((c) => c.id === reply.classification.id)
        ? cs.map((c) => (c.id === reply.classification.id ? reply.classification : c)) : [...cs, reply.classification]));
      recordCreate("wall run", [reply.item]);
      setPendingRun(null);
      // A wall type with no construction in the legend (or one the estimator added) asks what goes on it, right on the wall.
      const run = reply.takeoff.rows.flatMap((r) => r.runs).find((r) => r.id === reply.item.id);
      if (run?.needs_material || (reply.classification.is_drywall === null && !reply.classification.build)) {
        setBuildFor(reply.item.id);
      } else if (run?.needs_double) {
        say("This wall has a different board on each side. It is marked red: right-click it and choose Double trace.");
      }
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    }
  }

  // The right-click menu closes on any click outside it.
  useEffect(() => {
    if (!wallMenu) return;
    const close = (e: PointerEvent) => { if (!(e.target as HTMLElement | null)?.closest?.(".wall-menu")) setWallMenu(null); };
    window.addEventListener("pointerdown", close);
    return () => window.removeEventListener("pointerdown", close);
  }, [wallMenu]);

  /** Right-click, "Double trace": the wall becomes two traces (face A and face B), each with its own materials. */
  async function doubleTrace(id: string) {
    setWallMenu(null);
    setError("");
    try {
      const reply = await api<WallBuildReply & { twin: TakeoffItem }>(`/items/${id}/double-trace`, { method: "POST" });
      setItems((xs) => [...xs.map((x) => (x.id === reply.item.id ? reply.item : x)), reply.twin]);
      setSelectedId(reply.item.id);
      setBuildClosed(null);
      setBuildFor(reply.item.id); // start with face A; click the other trace for face B
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function singleTrace(id: string) {
    setWallMenu(null);
    setError("");
    try {
      const reply = await api<WallBuildReply & { removed: string | null }>(`/items/${id}/double-trace`, { method: "DELETE" });
      setItems((xs) => xs.filter((x) => x.id !== reply.removed).map((x) => (x.id === reply.item.id ? reply.item : x)));
      setSelectedId(reply.item.id);
      setBuildClosed(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function saveBuild(body: BuildSave) {
    if (!buildItem) return false;
    setError("");
    try {
      const reply = await api<WallBuildReply>(`/items/${buildItem.id}/wall-build`, { method: "PUT", body });
      setItems((xs) => xs.map((x) => (x.id === reply.item.id ? reply.item : x)));
      setClasses((cs) => cs.map((c) => (c.id === reply.classification.id ? reply.classification : c)));
      setBuildFor(null);
      setBuildClosed(buildItem.id);
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    }
  }

  async function createItem(points: Point[]) {
    if (!sheet) return;
    if (tool === "linear") {
      // A traced wall is always a legend wall type: the estimator names it (and its colour) right after tracing.
      if (!sheet.scale_verified || !sheet.pixels_per_foot) {
        setError("Verify this floor plan's scale first (Height panel, step 1).");
        return;
      }
      if (!sheet.wall_height_ft) {
        setError("Save this floor's wall height first (Height panel, step 2).");
        return;
      }
      if (!takeoff || takeoff.tags.length === 0) {
        setError(takeoff ? "No wall types were read from the legend yet. Wait for the PDF to finish processing." : "The wall types are still loading. Try again in a moment.");
        if (!takeoff) void fetchTakeoff();
        return;
      }
      setPendingRun(points);
      return;
    }
    if (!active) return;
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

  async function saveHeight(feet: number | null, note: string | null) {
    setError("");
    try {
      setSheet(await api<Sheet>(`/sheets/${sheetId}`, { method: "PATCH", body: { wall_height_ft: feet, wall_height_note: note } }));
      return true;
    } catch (reason) {
      setError((reason as Error).message);
      return false;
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
  // The wall whose materials are open: one the estimator selected, or one that was just traced and needs them.
  const buildId = buildFor || (tool === "select" && selectedId && buildClosed !== selectedId ? selectedId : "");
  const buildItem = !pendingRun ? items.find((it) => it.id === buildId && it.kind === "linear") : undefined;
  const buildCond = buildItem ? classes.find((c) => c.id === buildItem.classification_id) : undefined;
  const showBuild = !!(buildItem && buildCond?.tag);
  // The counted materials of the selected wall, shown read-only (right-click, Show materials, or the panel).
  const shownRow = showFor && selectedId === showFor && !showBuild
    ? takeoff?.rows.find((r) => r.runs.some((run) => run.id === showFor || run.twin_id === showFor)) : undefined;
  const shownRun = shownRow?.runs.find((run) => run.id === showFor || run.twin_id === showFor);
  // Tag marks are shown once the scale is verified and the estimator has entered this floor's wall height.
  const canShowWalls = !!(workflow?.scale_verified && workflow.red_ready && sheet?.wall_height_ft);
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
  const hasSel = !!sel;
  const menus: Menu[] = [
    { name: "File", items: [
      { label: "Back to the project", href: `/projects/${projectId}` },
      { label: "Upload or replace a PDF…", href: `/projects/${projectId}?upload=1` },
      { divider: true, label: "-" },
      { label: "Export to Excel", onClick: () => void download(`/projects/${projectId}/export.xlsx`, "takeoff.xlsx") },
      { label: "Export to PDF", onClick: () => void download(`/projects/${projectId}/export.pdf`, "takeoff.pdf") },
      { label: "Export to CSV", onClick: () => void download(`/projects/${projectId}/export.csv`, "takeoff.csv") },
    ] },
    { name: "Edit", items: [
      { label: "Undo", shortcut: "Ctrl+Z", disabled: !undoStack.current.length, onClick: () => void step("undo") },
      { label: "Redo", shortcut: "Ctrl+Shift+Z", disabled: !redoStack.current.length, onClick: () => void step("redo") },
      { divider: true, label: "-" },
      { label: "Copy", shortcut: "Ctrl+C", disabled: !hasSel, onClick: copySelected },
      { label: "Paste", shortcut: "Ctrl+V", disabled: !clipboard, onClick: () => void pasteItem() },
      { label: "Duplicate", shortcut: "Ctrl+D", disabled: !hasSel, onClick: () => void pasteItem(selectedId || undefined) },
      { label: "Delete", shortcut: "Del", disabled: !hasSel, onClick: () => selectedId && void deleteItem(selectedId) },
    ] },
    { name: "Object", items: [
      { label: "Bigger 10%", shortcut: "]", disabled: !hasSel, onClick: () => void resizeSelected(1.1) },
      { label: "Smaller 10%", shortcut: "[", disabled: !hasSel, onClick: () => void resizeSelected(1 / 1.1) },
      { label: "Resize to…", disabled: !hasSel, onClick: resizeTo },
      { divider: true, label: "-" },
      { label: "Double trace wall (two sides)", disabled: !(sel?.kind === "linear") || !!(sel?.evidence as { face?: string } | null)?.face, onClick: () => selectedId && void doubleTrace(selectedId) },
      { label: "Back to one trace", disabled: !(sel?.evidence as { face?: string } | null)?.face, onClick: () => selectedId && void singleTrace(selectedId) },
      { label: "Show materials", disabled: sel?.kind !== "linear", onClick: () => { if (selectedId) { setShowFor(selectedId); setBuildFor(null); setBuildClosed(selectedId); } } },
      { label: "Change materials…", disabled: sel?.kind !== "linear", onClick: () => { if (selectedId) { setShowFor(null); setBuildClosed(null); setBuildFor(selectedId); } } },
    ] },
    { name: "Select", items: [
      { label: "Select tool", shortcut: "V", onClick: () => chooseTool("select") },
      { label: "Deselect", shortcut: "Esc", disabled: !hasSel, onClick: () => setSelectedId(null) },
      { divider: true, label: "-" },
      { label: "Previous sheet", disabled: !prev, href: prev ? `/projects/${projectId}/sheets/${prev.id}` : undefined },
      { label: "Next sheet", disabled: !next, href: next ? `/projects/${projectId}/sheets/${next.id}` : undefined },
    ] },
    { name: "View", items: [
      { label: "Zoom in", onClick: () => setZoomSignal({ n: Date.now(), factor: 1.25 }) },
      { label: "Zoom out", onClick: () => setZoomSignal({ n: Date.now(), factor: 0.8 }) },
      { label: "Fit the sheet", shortcut: "0", onClick: () => setFitSignal((n) => n + 1) },
    ] },
    { name: "Window", items: [
      { label: "Side panel (height and walls)", checked: showSide, onClick: () => setShowSide((v) => !v) },
      { label: "Sheet pages strip", checked: showStrip, onClick: () => setShowStrip((v) => !v) },
    ] },
    { name: "Help", items: [
      { label: "Tools and shortcuts", shortcut: "?", onClick: () => setHelpOpen(true) },
    ] },
  ];
  const scaleNote = !sheet?.scale_verified ? "unverified"
    : sheet.scale_verification?.method === "automatic" ? "auto-verified" : "verified";

  return (
    <div className="viewer-shell">
      <div className="viewer-toolbar" role="toolbar" aria-label="Menu and sheet">
        <div className="sheet-id">
          <Link href={`/projects/${projectId}`} className="btn ghost icon" title="Back to the project" aria-label="Back to the project" style={{ border: "none" }}>
            <Icon name="back" size={18} />
          </Link>
          <strong>{sheet?.number}</strong>
          <span className="t" title={sheet?.title}>{sheet?.title}</span>
          <a className="btn ghost icon" style={{ border: "none", opacity: prev ? 1 : .35, pointerEvents: prev ? "auto" : "none" }}
            href={prev ? `/projects/${projectId}/sheets/${prev.id}` : undefined} title="Previous sheet" aria-label="Previous sheet"><Icon name="back" size={15} /></a>
          <a className="btn ghost icon" style={{ border: "none", opacity: next ? 1 : .35, pointerEvents: next ? "auto" : "none" }}
            href={next ? `/projects/${projectId}/sheets/${next.id}` : undefined} title="Next sheet" aria-label="Next sheet"><Icon name="next" size={15} /></a>
        </div>
        <MenuBar menus={menus} />
        <span className="spacer" />
        <button className="tool" disabled={!undoStack.current.length} onClick={() => step("undo")} title="Undo (Ctrl+Z)" aria-label="Undo"><Icon name="undo" size={18} /></button>
        <button className="tool" disabled={!redoStack.current.length} onClick={() => step("redo")} title="Redo (Ctrl+Shift+Z)" aria-label="Redo"><Icon name="redo" size={18} /></button>
        <span className="tbar-sep" />
        <button className="tool" onClick={() => void download(`/projects/${projectId}/export.xlsx`, "takeoff.xlsx")} title="Export the takeoff to an Excel sheet">
          <Icon name="excel" size={18} />Excel
        </button>
        <button className="tool" onClick={() => void download(`/projects/${projectId}/export.pdf`, "takeoff.pdf")} title="Export the takeoff to a PDF">
          <Icon name="pdf" size={18} />PDF
        </button>
        <Link className="tool" href={`/projects/${projectId}?upload=1`} title="Upload a PDF, or replace one that went wrong">
          <Icon name="upload" size={18} />Upload PDF
        </Link>
      </div>

      <div className="viewer-body">
        <ToolRail tool={tool} onChoose={chooseTool} disabled={{ calibrate: busy || processing }} />
        {showStrip && <nav className="strip" aria-label="Select PDF page">
          {sheets.map((s) => (
            <StripThumb key={s.id} sheet={s} on={s.id === sheetId} href={`/projects/${projectId}/sheets/${s.id}`} />
          ))}
        </nav>}

        {sheet ? (
          <Viewer
            imageUrl={imageUrl}
            width={sheet.width}
            height={sheet.height}
            ppf={sheet.pixels_per_foot}
            items={items}
            doubleFlags={doubleFlags}
            classifications={classes}
            active={active}
            tool={tool}
            selectedId={selectedId}
            onSelect={(id) => { setSelectedId(id); if (id) setSelectedWallId(null); }}
            onCreate={createItem}
            onDelete={deleteItem}
            onCalibrate={calibrate}
            fitSignal={fitSignal}
            wallOverlays={overlays}
            onWallMenu={(id, x, y) => { setStageMenu(null); setWallMenu({ id, x, y }); }}
            onStageMenu={(x, y, at) => { setWallMenu(null); setStageMenu({ x, y, at }); }}
            onFloor={createFloor}
            onNotice={setError}
            fillAt={fillAt}
            zoomSignal={zoomSignal}
            sideLines={showBuild && buildItem && !(buildItem.evidence as { face?: string } | null)?.face ? { itemId: buildItem.id, active: buildSide, onPick: setBuildSide } : null}
            showDetections={canShowWalls && showDetections}
            showAnnotations={canShowWalls && showAnnotations}
            selectedWallId={selectedWallId}
            selectWall={selectWall}
            focusWall={focusWall}
            marker={marker}
            onUpdate={updateItem}
            onCutout={cutout}
          />
        ) : (
          <div className="canvas-wrap" />
        )}

        {pendingRun && sheet && takeoff && (
          <TagPicker palette={takeoff.palette} tags={takeoff.tags}
            lengthFt={sheet.pixels_per_foot ? polylineLength(pendingRun) / sheet.pixels_per_foot : null}
            heightFt={sheet.wall_height_ft ?? null} onSave={saveWallRun} onCancel={() => setPendingRun(null)} />
        )}

        {showBuild && buildItem && buildCond && (
          <WallBuildPopup key={buildItem.id} item={buildItem} condition={buildCond}
            lengthFt={buildItem.quantity} heightFt={sheet?.wall_height_ft ?? null}
            activeSide={buildSide} onActiveSide={setBuildSide} onSave={saveBuild}
            onClose={() => { setBuildFor(null); setBuildClosed(buildItem.id); }} />
        )}

        {shownRow && shownRun && (
          <MaterialsPopup tag={shownRow.tag} color={shownRow.color} run={shownRun}
            onClose={() => setShowFor(null)}
            onEdit={() => { setShowFor(null); setBuildClosed(null); setBuildFor(shownRun.id); }} />
        )}

        {wallMenu && (() => {
          const target = items.find((x) => x.id === wallMenu.id);
          const isWall = target?.kind === "linear" && (target.evidence as { kind?: string } | null)?.kind === "wall_run";
          const doubled = !!(target?.evidence as { face?: string } | null)?.face;
          const close = () => setWallMenu(null);
          return (
            <div className="wall-menu" role="menu" style={{ left: Math.min(wallMenu.x, window.innerWidth - 250), top: Math.max(8, Math.min(wallMenu.y, window.innerHeight - 380)) }}
              onKeyDown={(e) => { if (e.key === "Escape") close(); }}>
              {isWall && (doubled
                ? <button type="button" role="menuitem" onClick={() => void singleTrace(wallMenu.id)}>Back to one trace</button>
                : <button type="button" role="menuitem" onClick={() => void doubleTrace(wallMenu.id)}>Double trace wall (two sides)</button>)}
              {isWall && <button type="button" role="menuitem" onClick={() => { setShowFor(wallMenu.id); setBuildFor(null); setBuildClosed(wallMenu.id); close(); }}>Show materials</button>}
              {isWall && <button type="button" role="menuitem" onClick={() => { setShowFor(null); setBuildClosed(null); setBuildFor(wallMenu.id); close(); }}>Change materials…</button>}
              <button type="button" role="menuitem" onClick={() => { copySelected(); close(); }}>Copy <kbd>Ctrl+C</kbd></button>
              <button type="button" role="menuitem" onClick={() => { void pasteItem(wallMenu.id); close(); }}>Duplicate <kbd>Ctrl+D</kbd></button>
              <button type="button" role="menuitem" onClick={() => { void resizeSelected(1.1); close(); }}>Bigger 10% <kbd>]</kbd></button>
              <button type="button" role="menuitem" onClick={() => { void resizeSelected(1 / 1.1); close(); }}>Smaller 10% <kbd>[</kbd></button>
              <button type="button" role="menuitem" onClick={() => { resizeTo(); close(); }}>Resize to…</button>
              <button type="button" role="menuitem" className="danger" onClick={() => { void deleteItem(wallMenu.id); close(); }}>Delete <kbd>Del</kbd></button>
            </div>
          );
        })()}

        {stageMenu && (
          <div className="wall-menu" role="menu" style={{ left: Math.min(stageMenu.x, window.innerWidth - 250), top: Math.max(8, Math.min(stageMenu.y, window.innerHeight - 140)) }}
            onKeyDown={(e) => { if (e.key === "Escape") setStageMenu(null); }}>
            <button type="button" role="menuitem" onClick={() => { setFillAt({ n: Date.now(), at: stageMenu.at }); setStageMenu(null); }}>Fill floor here</button>
            <button type="button" role="menuitem" disabled={!clipboard}
              onClick={() => { void pasteItem(undefined, stageMenu.at); setStageMenu(null); }}>Paste here <kbd>Ctrl+V</kbd></button>
            <button type="button" role="menuitem" onClick={() => { setFitSignal((n) => n + 1); setStageMenu(null); }}>Fit sheet <kbd>0</kbd></button>
          </div>
        )}

        {notice && <div className="toast-info" role="status">{notice}</div>}

        {helpOpen && (
          <div className="po-backdrop" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts" onClick={() => setHelpOpen(false)}>
            <div className="po-card" style={{ textAlign: "left", justifyItems: "stretch" }} onClick={(e) => e.stopPropagation()}>
              <h2>Tools and shortcuts</h2>
              <ul className="help-list">
                {ALL_TOOLS.map((t) => <li key={t.id}><kbd>{t.key.toUpperCase()}</kbd> <b>{t.label}</b> <span className="muted">{t.hint}</span></li>)}
                <li><kbd>Ctrl+C</kbd> <kbd>Ctrl+V</kbd> <b>Copy and paste</b> <span className="muted">the selected wall or area, with its materials</span></li>
                <li><kbd>Ctrl+D</kbd> <b>Duplicate</b></li>
                <li><kbd>[</kbd> <kbd>]</kbd> <b>Smaller / bigger</b> <span className="muted">by 10%, about the middle of the selected wall or area</span></li>
                <li><kbd>Del</kbd> <b>Delete</b> <kbd>Ctrl+Z</kbd> <b>Undo</b> <kbd>Ctrl+Shift+Z</kbd> <b>Redo</b></li>
                <li><kbd>0</kbd> <b>Fit the sheet</b> <kbd>Space</kbd>+drag <b>move around</b> <kbd>Shift</kbd> <b>straight lines</b></li>
                <li><b>Right-click</b> <span className="muted">a wall for materials, double trace, copy, resize; the empty sheet for fill floor and paste</span></li>
              </ul>
              <button className="primary" onClick={() => setHelpOpen(false)}>Close</button>
            </div>
          </div>
        )}

        {error && (
          <div className="toast-error" role="alert">
            <Icon name="alert" size={16} className="muted" />
            <span style={{ flex: 1 }}>{error}</span>
            <button className="ghost icon small" onClick={() => setError("")} aria-label="Dismiss"><Icon name="close" size={14} /></button>
          </div>
        )}

        {showSide && <aside className="side" aria-label="Wall height">
          <div className="side-tabs" role="tablist">
            <button role="tab" aria-selected="true" className="active">Height</button>
          </div>
          <div className="side-body">
            {workflowLoadError && (
              <div className="wall-review-callout wall-review-error" role="alert">
                <span>{workflowLoadError}</span>
                {!processing && <button className="small" onClick={fetchWorkflow}>Reload</button>}
              </div>
            )}
            {sheet && (
              <HeightPanel projectId={projectId} sheet={sheet} workflow={workflow} busy={busy}
                onVerifyScale={() => updateScale()} onSaveHeight={saveHeight} onLocate={locateWall}
                takeoff={takeoff} onRemoveRun={(id) => void deleteItem(id)}
                floorName={sheet.title || sheet.number} selectedId={selectedId}
                onSelectRun={(id) => { setTool("select"); setSelectedId(id); setShowFor(null); setBuildClosed(null); }}
                onShowMaterials={(id) => { setTool("select"); setSelectedId(id); setBuildFor(null); setBuildClosed(id); setShowFor(id); }} />
            )}
          </div>
        </aside>}
      </div>

      <footer className="statusbar" aria-live="polite">
        <span className="scale-ctl">
          Scale
          <select aria-label="Scale" value={presetValue} disabled={!sheet || busy || processing}
            onChange={(e) => {
              const p = SCALE_PRESETS.find((x) => x.label === e.target.value);
              if (p && sheet) void updateScale({ pixels_per_foot: sheet.dpi * p.inchesPerFoot, scale_text: p.label, scale_source: "preset" });
            }}>
            <option value="">{sheet?.pixels_per_foot ? sheet.scale_text || "Custom" : "Set scale…"}</option>
            {SCALE_PRESETS.map((p) => <option key={p.label} value={p.label}>{p.label}</option>)}
          </select>
          <button type="button" className="small" disabled={busy || processing} onClick={() => chooseTool("calibrate")} title="Click two ends of a known length (K)">Calibrate</button>
          {sheet && <span className={sheet.scale_verified ? "" : "warn"}>{sheet.pixels_per_foot ? `(${scaleNote})` : ""}</span>}
        </span>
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
