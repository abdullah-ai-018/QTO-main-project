"use client";

/**
 * The flooring plan screen. It is laid out like the drywall one, from the same shared viewer parts, with flooring's
 * conditions where drywall has walls. Flooring's own: every condition, piece, markup and remembered view is read and
 * written with trade "flooring", so nothing here shows or changes another trade's work. The sheet and its scale are
 * shared by every trade.
 */
import dynamic from "next/dynamic";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { MarkupKind, Tool } from "@/components/viewer/Viewer";
import Icon from "@/components/layout/Icon";
import { flipTheme, useTheme } from "@/components/layout/ThemeToggle";
import PlanLoading from "@/components/viewer/PlanLoading";
import ContextMenu, { type MenuEntry } from "@/components/viewer/ContextMenu";
import { ALL_TOOLS } from "@/components/viewer/tools";
import ToolsBar from "@/components/viewer/ToolsBar";
import LeftPanel, { type LeftTab } from "@/components/viewer/LeftPanel";
import ViewBar from "@/components/viewer/ViewBar";
import FloatTools from "@/components/viewer/FloatTools";
import { type RibbonAction, type RibbonTab } from "@/components/viewer/TopRibbon";
import ViewerHeader from "@/components/viewer/ViewerHeader";
import PlanGallery from "@/components/viewer/PlanGallery";
import QuantityDrawer from "@/components/viewer/QuantityDrawer";
import ValuePrompt from "@/components/viewer/ValuePrompt";
import { addTab, readTabs, writeTabs, type OpenTab } from "@/components/viewer/SheetTabs";
import PlanBar from "@/components/viewer/PlanBar";
import ProcessingPopup from "@/components/project/ProcessingPopup";
import { api, downloadFile, useApiImage } from "@/lib/api";
import { formatQty, parseFeet, SCALE_PRESETS } from "@/lib/geometry";
import { keysBelongToPopup } from "@/lib/keyboard";
import { usePopup } from "@/lib/popup";
import { rememberTrade, sheetHref } from "@/lib/routes";
import type { Classification, Kind, Point, Sheet, SheetMarkup, SheetSummary, TakeoffItem } from "@/lib/types";
import FlooringConditions from "./components/FlooringConditions";
import FlooringRightPanel, { type RightTab } from "./components/FlooringRightPanel";
import FlooringTree from "./components/FlooringTree";
import { type ConditionType, useFlooringSetup } from "./lib/conditionTypes";
import { netOf, quantityText, unitOf } from "./lib/quantity";
import FlooringReview, { finishPlanElsewhere, isProposal, proposalIndex, proposalItems, reshape, type Analysis } from "./components/FlooringReview";
import "@/components/viewer/viewer-night.css";
import "@/components/viewer/viewer-studio.css";
import TakeoffProgress from "./components/TakeoffProgress";
import { analyzeSheet, type JobProgress } from "./lib/analyzeJob";
import "./flooring.css";

const Viewer = dynamic(() => import("@/components/viewer/Viewer"), {
  ssr: false,
  loading: () => <div className="canvas-wrap"><PlanLoading /></div>,
});

/** The condition a new segment is measured under (a line that is not a wall). */
const SEGMENT_NAME = "Segment";
const SEGMENT_COLOR = "#f97316";
/** The colours of markups, cycled by the Markup Color button. */
const MARK_COLORS = [
  { name: "Red", hex: "#dc2626" },
  { name: "Blue", hex: "#2563eb" },
  { name: "Green", hex: "#16a34a" },
  { name: "Yellow", hex: "#eab308" },
  { name: "Black", hex: "#111827" },
];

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
const TRADE = "flooring";
const OF_TRADE = `?trade=${TRADE}`;
/** The words for the shared viewer's tools, where its own speak of walls. */
const HINTS: Partial<Record<Tool, string>> = {
  select: "Drag corners to edit · Alt+click a corner to remove it · Delete removes · Right-click for copy and resize",
  linear: "Click to start a line: wall base, transition or wall tile",
  area: "Click the corners of the floor area",
};
const BAR_HINTS: Partial<Record<Tool, string>> = {
  select: "Click a piece to select it. Drag its corners to reshape it.",
  linear: "Trace along the wall or transition line; double-click to finish. Its length is counted.",
  cutout: "Cut a column or shaft out of the selected floor",
};

export default function FlooringWorkspace() {
  const { id: projectId, sheetId } = useParams<{ id: string; sheetId: string }>();
  return <SheetWorkspace key={sheetId} projectId={projectId} sheetId={sheetId} />;
}

function SheetWorkspace({ projectId, sheetId }: { projectId: string; sheetId: string }) {
  const [sheet, setSheet] = useState<Sheet | null>(null);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [classes, setClasses] = useState<Classification[]>([]);
  const [items, setItems] = useState<TakeoffItem[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [tool, setTool] = useState<Tool>("select");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [fitSignal, setFitSignal] = useState(0);
  const [error, setError] = useState("");
  const [sheetFailed, setSheetFailed] = useState(false);
  const [imageFailed, setImageFailed] = useState(false);
  // An error message leaves by itself; its close button dismisses it sooner.
  useEffect(() => {
    if (!error) return;
    const timer = window.setTimeout(() => setError(""), 8000);
    return () => window.clearTimeout(timer);
  }, [error]);
  const [marker, setMarker] = useState<Point | null>(null);
  const setup = useFlooringSetup();
  useEffect(() => { rememberTrade(TRADE); }, []); // the project page and its BOQ open in flooring too
  const types = useMemo(() => setup?.types || [], [setup]);
  const [busy, setBusy] = useState(false);
  // The plan opens only when the whole processing of its PDF is done; the popup reports it (null until the first status).
  const [planReady, setPlanReady] = useState<boolean | null>(null);
  const gated = planReady !== true;
  // The running takeoff: what it is doing (for the popup), and the switch that stops waiting for it.
  const [job, setJob] = useState<(JobProgress & { startedAt: number }) | null>(null);
  const jobRef = useRef<AbortController | null>(null);
  const finding = job !== null; // rooms are being looked for
  const stopFinding = useCallback(() => {
    jobRef.current?.abort();
    jobRef.current = null;
    setJob(null);
  }, []);
  useEffect(() => stopFinding, [projectId, sheetId, stopFinding]); // leaving the plan stops the polling
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [tileHeight, setTileHeight] = useState("");

  // The open plans are kept per project; the plan on screen is always one of them.
  useEffect(() => {
    if (!projectId || !sheetId) return;
    setTabs(sheet && sheet.id === sheetId ? addTab(projectId, { sheetId, label: `${sheet.number} ${sheet.title || ""}`.trim() }) : readTabs(projectId));
  }, [projectId, sheetId, sheet]);

  function closeTab(id: string) {
    const left = readTabs(projectId).filter((t) => t.sheetId !== id);
    writeTabs(projectId, left);
    setTabs(left);
    if (id === sheetId) {
      const next = left[left.length - 1];
      window.location.assign(next ? sheetHref(projectId, next.sheetId, TRADE) : `/projects/${projectId}`);
    }
  }
  const [itemMenu, setItemMenu] = useState<{ id: string; x: number; y: number; at: Point } | null>(null);
  const [stageMenu, setStageMenu] = useState<{ x: number; y: number; at: Point } | null>(null);
  const [clipboard, setClipboard] = useState<string | null>(null);
  const [pasteStep, setPasteStep] = useState(0);
  const [zoomSignal, setZoomSignal] = useState<{ n: number; factor?: number; to?: number } | null>(null);
  const [fillAt, setFillAt] = useState<{ n: number; at: Point; near?: boolean } | null>(null);
  const [notice, setNotice] = useState("");
  const [showSide, setShowSide] = useState(true);
  const [tabs, setTabs] = useState<OpenTab[]>([]);
  const [ask, setAsk] = useState<{ kind: "calibrate"; pixels: number } | { kind: "resize" } | { kind: "note"; at: Point } | { kind: "section" } | null>(null);
  const [ortho, setOrtho] = useState(false);
  const [snapPoints, setSnapPoints] = useState(true);
  const [showGrid, setShowGrid] = useState(false);
  const [snapGrid, setSnapGrid] = useState(false);
  const [leftOpen, setLeftOpen] = useState(true);
  const [leftTab, setLeftTab] = useState<LeftTab>("layers");
  const [rightTab, setRightTab] = useState<RightTab>("takeoff");
  const [locks, setLocks] = useState<Set<string>>(new Set());
  const [leftSeed, setLeftSeed] = useState<{ n: number; q: string; tab: LeftTab } | null>(null);
  const [cursorAt, setCursorAt] = useState<Point | null>(null);
  const [zoomScale, setZoomScale] = useState(1);
  const [galleryOpen, setGalleryOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [markups, setMarkups] = useState<SheetMarkup[]>([]);
  const [selectedMarkupId, setSelectedMarkupId] = useState<string | null>(null);
  const [markIdx, setMarkIdx] = useState(0);
  const markColor = MARK_COLORS[markIdx].hex;
  // The folder tree and the quantity list. What is hidden, and which folders and panels are open, are remembered for the
  // project, so they stay the same on every floor plan.
  const [floors, setFloors] = useState<SheetSummary[] | null>(null);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [folders, setFolders] = useState<Record<string, boolean>>({});
  const [listOpen, setListOpen] = useState(false);
  const viewKey = `cl-view:${TRADE}:${projectId}`;
  const viewLoaded = useRef(false);
  const [overlayId, setOverlayId] = useState<string | null>(null);
  const [overlayOpacity, setOverlayOpacity] = useState(35);
  const [overlayOpen, setOverlayOpen] = useState(false);
  const darkTheme = useTheme() === "dark";
  const imageInput = useRef<HTMLInputElement>(null);
  const router = useRouter();
  useEffect(() => {
    try {
      const kept = JSON.parse(localStorage.getItem(viewKey) || "{}") as { hidden?: string[]; folders?: Record<string, boolean>; panel?: boolean; list?: boolean };
      setHidden(new Set(kept.hidden || []));
      setFolders(kept.folders || {});
      if (kept.panel === false) setShowSide(false);
      if (kept.list) setListOpen(true);
    } catch {
      /* nothing kept: everything shows */
    }
    viewLoaded.current = true;
  }, [viewKey]);
  useEffect(() => {
    if (!viewLoaded.current) return;
    try {
      localStorage.setItem(viewKey, JSON.stringify({ hidden: [...hidden], folders, panel: showSide, list: listOpen }));
    } catch {
      /* private window: kept for this visit only */
    }
  }, [viewKey, hidden, folders, showSide, listOpen]);
  // The sheet refits once the quantity list has finished sliding, so the plan never stays tiny in the strip left over.
  useEffect(() => {
    const t = window.setTimeout(() => setFitSignal((n) => n + 1), 350);
    return () => window.clearTimeout(t);
  }, [listOpen]);
  const showTypes = (ids: string[], show: boolean) => {
    setHidden((h) => {
      const next = new Set(h);
      for (const id of ids) if (show) next.delete(id); else next.add(id);
      return next;
    });
    // A hidden piece cannot stay selected: its handles would be on a line that is not drawn.
    if (!show && items.some((x) => x.id === selectedId && ids.includes(x.classification_id))) setSelectedId(null);
  };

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
    if (!ids.length) return;
    // What was just drawn is shown, even if its condition was hidden.
    setHidden((h) => (created.some((c) => h.has(c.classification_id)) ? new Set([...h].filter((id) => !created.some((c) => c.classification_id === id))) : h));
    let removed = ids; // what the last undo took away, so redo brings the same pair back
    record({ label, undo: async () => { removed = ids; await removeItems(removed); }, redo: () => restoreItems(removed) });
  };
  const stepQueue = useRef<Promise<void>>(Promise.resolve());
  /** Undo and redo run one after the other, so two quick presses are both done instead of the second being lost. */
  function step(dir: "undo" | "redo") {
    stepQueue.current = stepQueue.current.then(() => runStep(dir));
  }
  async function runStep(dir: "undo" | "redo") {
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
      setItems(await api<TakeoffItem[]>(`/sheets/${sheetId}/items${OF_TRADE}`));
    } finally {
      historyBusy.current = false;
      bump();
    }
  }
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = document.activeElement;
      if (el && ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName)) return;
      if (keysBelongToPopup(e)) return;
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

  /** Copy and paste: the same condition and shape as a new item, a little way off (or where you right-clicked). */
  const copySelected = () => {
    if (!selectedId) return;
    setClipboard(selectedId);
    setPasteStep(0);
    say("Copied. Press Ctrl+V to paste it, or right-click where it should go.");
  };
  async function pasteItem(sourceId?: string, at?: Point) {
    const source = items.find((x) => x.id === (sourceId || clipboard));
    if (!source) {
      if (!sourceId && clipboard) say("The item you copied was deleted. Copy another one first.");
      return;
    }
    const step = sourceId ? 1 : pasteStep + 1;
    const dx = at ? at[0] - source.points[0][0] : 30 * step;
    const dy = at ? at[1] - source.points[0][1] : 30 * step;
    try {
      const copy = await api<TakeoffItem>(`/items/${source.id}/duplicate`, { method: "POST", body: { dx, dy } });
      setItems((xs) => [...xs, copy]);
      setSelectedId(copy.id);
      if (!sourceId) setPasteStep(step);
      recordCreate("paste", [copy]);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  /** Make the selected piece bigger or smaller about its middle. */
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
    setAsk({ kind: "resize" });
  }
  /** Fill floor: an area of its own "Floor" condition, light-coloured, made from the outline of a closed room. */
  async function createFloor(points: Point[]) {
    if (!sheet) return;
    try {
      // The condition being drawn, when it is an area; otherwise the plain floor finish.
      let floor = active?.kind === "area" ? active : classes.find((c) => c.kind === "area" && c.tag === "floor" && c.name === FLOOR_NAME);
      if (!floor) {
        floor = await api<Classification>(`/projects/${projectId}/classifications`, {
          body: { trade: TRADE, tag: "floor", name: FLOOR_NAME, kind: "area", color: "#38bdf8", waste_pct: 0 },
        });
        setClasses((cs) => [...cs, floor!]);
      }
      const made = await api<TakeoffItem>(`/sheets/${sheet.id}/items`, { body: { classification_id: floor.id, points } });
      setItems((xs) => [...xs, made]);
      recordCreate("fill floor", [made]);
      setTool("select");
      setSelectedId(made.id);
      say(made.quantity !== null ? `Floor filled: ${formatQty("area", made.quantity)}` : "Floor filled. Set the scale to see its area.");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  /** Segment: a measured line that is no condition of its own. Kept under a "Segment" condition, made the first time it is needed. */
  async function createSegment(points: Point[]) {
    if (!sheet) return;
    try {
      let line = classes.find((c) => c.kind === "linear" && c.name === SEGMENT_NAME);
      if (!line) {
        line = await api<Classification>(`/projects/${projectId}/classifications`, {
          body: { trade: TRADE, name: SEGMENT_NAME, kind: "linear", color: SEGMENT_COLOR, waste_pct: 0 },
        });
        setClasses((cs) => [...cs, line!]);
      }
      const made = await api<TakeoffItem>(`/sheets/${sheet.id}/items`, { body: { classification_id: line.id, points } });
      setItems((xs) => [...xs, made]);
      recordCreate("segment", [made]);
      say(made.quantity !== null ? `Segment: ${formatQty("linear", made.quantity)}` : "Segment drawn. Set the scale to see its length.");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  /** New Section: a new area condition with its own name, ready for the Area tool. */
  async function createSection(name: string) {
    try {
      const made = await api<Classification>(`/projects/${projectId}/classifications`, {
        body: { trade: TRADE, tag: "floor", name, kind: "area", color: "#8b5cf6", waste_pct: 0 },
      });
      setClasses((cs) => [...cs, made]);
      setActiveId(made.id);
      setTool("area");
      setSelectedId(null);
      say(`Section "${name}" is ready. Draw its areas with the Area tool.`);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  // ---------- markups: pen lines, highlights, notes and pictures (kept on the server, with Undo) ----------
  const byTime = (xs: SheetMarkup[]) => [...xs].sort((a, b) => a.created_at.localeCompare(b.created_at));
  async function removeMarkups(ids: string[]) {
    await Promise.all(ids.map((id) => api(`/markups/${id}`, { method: "DELETE" })));
    setMarkups((xs) => xs.filter((x) => !ids.includes(x.id)));
    setSelectedMarkupId((sel) => (sel && ids.includes(sel) ? null : sel));
  }
  async function restoreMarkups(ids: string[]) {
    const back = await Promise.all(ids.map((id) => api<SheetMarkup>(`/markups/${id}/restore`, { method: "POST" })));
    setMarkups((xs) => byTime([...xs.filter((x) => !ids.includes(x.id)), ...back]));
  }
  async function addMarkup(body: { kind: MarkupKind | "image"; points: Point[]; text?: string; data?: string }) {
    try {
      const made = await api<SheetMarkup>(`/sheets/${sheetId}/markups${OF_TRADE}`, { body: { ...body, color: markColor } });
      setMarkups((xs) => [...xs, made]);
      record({ label: "markup", undo: () => removeMarkups([made.id]), redo: () => restoreMarkups([made.id]) });
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function deleteMarkup(id: string) {
    try {
      await removeMarkups([id]);
      record({ label: "delete markup", undo: () => restoreMarkups([id]), redo: () => removeMarkups([id]) });
    } catch (e) {
      setError((e as Error).message);
    }
  }
  /** A markup was drawn with the pen, the highlighter or the note tool. A note asks for its text first. */
  function markDrawn(kind: MarkupKind, points: Point[]) {
    if (kind === "note") setAsk({ kind: "note", at: points[0] });
    else void addMarkup({ kind, points });
  }
  /** Image: a picture from this computer, put in the middle of the plan at most 30% of its width. */
  function placePicture(file: File) {
    if (!sheet) return;
    if (!file.type.startsWith("image/")) { setError("Choose a picture file (PNG, JPEG or similar)."); return; }
    if (file.size > 2_000_000) { setError("That picture is larger than 2 MB. Choose a smaller one."); return; }
    const reader = new FileReader();
    reader.onload = () => {
      const data = String(reader.result);
      const img = new window.Image();
      img.onload = () => {
        if (!img.naturalWidth) { setError("That picture could not be read."); return; }
        const w = Math.min(img.naturalWidth, sheet.width * 0.3);
        const h = w * (img.naturalHeight / img.naturalWidth);
        const x = (sheet.width - w) / 2, y = (sheet.height - h) / 2;
        void addMarkup({ kind: "image", points: [[x, y], [x + w, y + h]], data });
      };
      img.src = data;
    };
    reader.readAsDataURL(file);
  }

  /** Email job: opens the mail program with the counted quantities. Nothing is sent, and no file is attached. */
  function emailJob() {
    const lines = classes.flatMap((c) => {
      const t = totals.get(c.id);
      return t && t.n ? [`${c.name}: ${quantityText(c, t.q)}`] : [];
    });
    const title = `${sheet?.number || ""} ${sheet?.title || ""}`.trim() || "this plan";
    const body = [`Takeoff for ${title}`, "", ...(lines.length ? lines : ["No items counted yet."]), "",
      "Attach the Excel file from the Project menu if needed."].join("\n");
    window.location.href = `mailto:?subject=${encodeURIComponent(`Takeoff ${title}`)}&body=${encodeURIComponent(body)}`;
  }

  /** Search plans: the first plan whose number or title holds the text opens. */
  function findPlan(text: string) {
    const term = text.trim().toLowerCase();
    if (!term) return;
    const hit = sheets.find((s) => `${s.number} ${s.title || ""}`.toLowerCase().includes(term));
    if (hit) { router.push(sheetHref(projectId, hit.id, TRADE)); return; }
    // Not a plan: look in what is on this plan (areas, lines, counts), then in the conditions of the project.
    const inItems = items.some((it) => { const c = classes.find((x) => x.id === it.classification_id); return `${c?.tag || ""} ${c?.name || ""}`.toLowerCase().includes(term); });
    const inTypes = classes.some((c) => `${c.tag} ${c.name}`.toLowerCase().includes(term));
    if (inItems || inTypes) setLeftSeed({ n: Date.now(), q: text.trim(), tab: inItems ? "elements" : "layers" });
    else say(`Nothing matches "${text.trim()}" in the plans, elements or takeoff.`);
  }

  function deleteSelected() {
    if (selectedId) void deleteItem(selectedId);
    else if (selectedMarkupId) void deleteMarkup(selectedMarkupId);
  }

  /** The download keeps the file name the server gives it. */
  const download = async (path: string, filename: string) => {
    try {
      await downloadFile(path, filename);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  // The image of the plan is not asked for before the processing is done: opening a plan is the gate.
  const [cleanView, setCleanView] = useState(false);
  const [cleanBox, setCleanBox] = useState<[number, number, number, number] | null>(null);
  useEffect(() => {
    if (!cleanView || !sheet || gated) { setCleanBox(null); return; }
    let live = true;
    api<{ box: [number, number, number, number] }>(`/sheets/${sheet.id}/clean-box`)
      .then((r) => { if (live) { setCleanBox(r.box); setFitSignal((n) => n + 1); } })
      .catch(() => { if (live) setCleanBox(null); });
    return () => { live = false; };
  }, [cleanView, sheet?.id, gated]); // eslint-disable-line react-hooks/exhaustive-deps
  // Make the clean picture quietly a moment after the plan opens (kept on the server), so the button answers at once.
  useEffect(() => {
    if (!sheet || gated) return;
    const t = setTimeout(() => { api(`/sheets/${sheet.id}/clean-box`).catch(() => {}); }, 2500);
    return () => clearTimeout(t);
  }, [sheet?.id, gated]); // eslint-disable-line react-hooks/exhaustive-deps
  // A small popup with a turning circle shows from the click until the new picture is on screen.
  const [cleanBusy, setCleanBusy] = useState<string | null>(null);
  const imageUrl = useApiImage(sheet && !gated ? `/sheets/${sheet.id}/image${cleanView ? "?clean=true&v=2" : ""}` : null, () => setImageFailed(true));
  /** Scale and calibration wait for the plan to be ready. */
  const locked = busy || gated;

  // Everyone working on this project sees each other's work. The sheet is re-read while a run is working on it, and
  // once when the estimator comes back to this tab; an idle sheet is not polled.
  const loaded = !!sheet;
  const fromPoll = useRef(false);
  const lastLocal = useRef(0);
  const lastSync = useRef(0);
  const syncing = useRef(false);
  const itemsKey = useRef("");
  useEffect(() => {
    if (fromPoll.current) fromPoll.current = false;
    else lastLocal.current = Date.now();
  }, [items]);
  const syncSheet = useCallback(async () => {
    if (document.hidden || syncing.current || historyBusy.current || Date.now() - lastLocal.current < 5000) return;
    syncing.current = true;
    try {
      const [fresh, cs] = await Promise.all([
        api<TakeoffItem[]>(`/sheets/${sheetId}/items${OF_TRADE}`),
        api<Classification[]>(`/projects/${projectId}/classifications${OF_TRADE}`),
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
    } finally {
      syncing.current = false;
      lastSync.current = Date.now();
    }
  }, [sheetId, projectId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!loaded) return;
    lastSync.current = Date.now();
    const back = () => { if (Date.now() - lastSync.current > 5000) void syncSheet(); };
    window.addEventListener("focus", back);
    document.addEventListener("visibilitychange", back);
    return () => { window.removeEventListener("focus", back); document.removeEventListener("visibilitychange", back); };
  }, [loaded, syncSheet]);
  useEffect(() => { itemsKey.current = JSON.stringify(items.map((x) => [x.id, x.points, x.classification_id, x.evidence])); }, [items]);

  useEffect(() => {
    let current = true;
    Promise.all([
      api<Sheet>(`/sheets/${sheetId}`),
      api<Sheet[]>(`/projects/${projectId}/sheets`),
      api<Classification[]>(`/projects/${projectId}/classifications${OF_TRADE}`),
      api<TakeoffItem[]>(`/sheets/${sheetId}/items${OF_TRADE}`),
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
      .catch((e) => { if (current) { setError(e.message); setSheetFailed(true); } });
    return () => { current = false; };
  }, [projectId, sheetId]);

  useEffect(() => setMarker(null), [selectedId]);
  useEffect(() => setAnalysis(null), [sheetId]); // proposed rooms belong to the plan they were read from
  useEffect(() => { if (!analysis) setSelectedId((id) => (id && isProposal(id) ? null : id)); }, [analysis]);

  // The markups of this plan.
  useEffect(() => {
    api<SheetMarkup[]>(`/sheets/${sheetId}/markups${OF_TRADE}`).then((xs) => setMarkups(xs)).catch(() => { /* shown empty; Undo still works */ });
  }, [sheetId]);

  const active = classes.find((c) => c.id === activeId) || null;

  const chooseTool = useCallback((t: Tool) => {
    if (t === "calibrate" && (locked)) return;
    setTool(t);
    if (t !== "select") setSelectedMarkupId(null);
    if (t !== "cutout") setSelectedId(null);
    // Keep the active condition in step with the drawing tool.
    const kind = drawKind(t);
    if (kind && active?.kind !== kind) {
      setActiveId(classes.find((c) => c.kind === kind && c.name !== SEGMENT_NAME)?.id || null);
    }
  }, [active, locked, classes]);

  const chooseClass = (c: Classification) => {
    setActiveId(c.id);
    setTool(c.kind);
    setSelectedId(null);
  };

  // Tool keyboard shortcuts.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = document.activeElement;
      if (el && ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName)) return;
      if (keysBelongToPopup(e)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = ALL_TOOLS.find((x) => x.key === e.key.toLowerCase());
      if (t) chooseTool(t.id);
      const extra: Record<string, Tool> = { g: "segment", y: "highlight", n: "note", u: "pen" };
      if (extra[e.key.toLowerCase()]) chooseTool(extra[e.key.toLowerCase()]);
      if (e.key === "0") setFitSignal((n) => n + 1);
      if (e.key === "]") void resizeSelected(1.1);
      if (e.key === "[") void resizeSelected(1 / 1.1);
      if (e.key === "?") setHelpOpen(true);
      if (e.key.toLowerCase() === "o") setOrtho((v) => !v);
      if (e.key === "+" || e.key === "=") setZoomSignal({ n: Date.now(), factor: 1.25 });
      if (e.key === "-") setZoomSignal({ n: Date.now(), factor: 0.8 });
      if (e.key.toLowerCase() === "p") setShowSide((v) => !v);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }); // eslint-disable-line react-hooks/exhaustive-deps
  const fetchFloors = useCallback(async () => {
    try {
      setFloors((await api<{ sheets: SheetSummary[] }>(`/trades/${TRADE}/projects/${projectId}/by-sheet`)).sheets);
    } catch {
      setFloors((f) => f || []); // the tree still lists the plans
    }
  }, [projectId]);
  // After a change settles (an edit is on screen before the server has it).
  useEffect(() => {
    if (!loaded) return;
    const timer = window.setTimeout(() => void fetchFloors(), 700);
    return () => window.clearTimeout(timer);
  }, [loaded, fetchFloors, items, classes, sheet?.pixels_per_foot]);

  async function putColor(id: string, color: string) {
    const made = await api<Classification>(`/classifications/${id}`, { method: "PATCH", body: { color } });
    setClasses((cs) => cs.map((c) => (c.id === id ? made : c)));
  }
  /** A condition's colour is one colour on every floor plan. */
  async function setTypeColor(id: string, color: string) {
    const before = classes.find((c) => c.id === id)?.color;
    if (!before || before === color) return;
    try {
      await putColor(id, color);
      record({ label: "colour", undo: () => putColor(id, before), redo: () => putColor(id, color) });
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function setWaste(c: Classification, percent: number) {
    try {
      const made = await api<Classification>(`/classifications/${c.id}`, { method: "PATCH", body: { waste_pct: percent } });
      setClasses((cs) => cs.map((x) => (x.id === c.id ? made : x)));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function addCondition(type: ConditionType, name: string, heightFt?: number) {
    setBusy(true);
    try {
      const made = await api<Classification>(`/projects/${projectId}/classifications`, {
        body: { trade: TRADE, name, kind: type.kind, color: type.color, tag: type.key, waste_pct: type.waste_pct ?? 0,
                ...(heightFt ? { height_ft: heightFt } : {}) },
      });
      setClasses((list) => [...list, made]);
      setActiveId(made.id);
      // A floor is filled, a base is traced, a door is clicked.
      setTool(type.kind === "area" ? "fill" : type.kind);
      setSelectedId(null);
      say(`${made.name} added. ${type.hint}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function editCondition(c: Classification, body: { name?: string; height_ft?: number }) {
    try {
      const made = await api<Classification>(`/classifications/${c.id}`, { method: "PATCH", body });
      setClasses((cs) => cs.map((x) => (x.id === c.id ? made : x)));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function removeCondition(condition: Classification) {
    // Only this sheet's pieces are loaded here, so no count is given that could understate what will go.
    if (!window.confirm(`Delete "${condition.name}" and everything measured under it, on every sheet? This cannot be undone.`)) return;
    setBusy(true);
    try {
      await api(`/classifications/${condition.id}`, { method: "DELETE" });
      setClasses((list) => list.filter((c) => c.id !== condition.id));
      setItems((list) => list.filter((i) => i.classification_id !== condition.id));
      setActiveId((was) => (was === condition.id ? null : was));
      // Undo cannot bring its pieces back, so the history is cleared rather than failing later.
      undoStack.current = [];
      redoStack.current = [];
      bump();
      say(`${condition.name} deleted.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function createItem(points: Point[]) {
    if (tool === "segment") {
      await createSegment(points);
      return;
    }
    if (!sheet) return;
    if (!active) { setError("Pick a condition first, or add one."); return; }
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
    if (isProposal(id)) { // a proposed room is not saved yet: deleting it only unticks it
      setPicked((was) => new Set([...was].filter((i) => i !== proposalIndex(id))));
      setSelectedId(null);
      return;
    }
    setItems((xs) => xs.filter((x) => x.id !== id));
    setSelectedId(null);
    try {
      await api(`/items/${id}`, { method: "DELETE" });
      record({ label: "delete", undo: () => restoreItems([id]), redo: () => removeItems([id]) });
    } catch (e) {
      setError((e as Error).message);
      setItems(await api<TakeoffItem[]>(`/sheets/${sheetId}/items${OF_TRADE}`));
    }
  }

  async function updateScale(values: Partial<Pick<Sheet, "pixels_per_foot" | "scale_text" | "scale_source">> = {}) {
    stopFinding();
    setAnalysis(null); // rooms proposed at the old scale would carry wrong areas and door widths
    setBusy(true);
    setError("");
    try {
      const s = await api<Sheet>(`/sheets/${sheetId}`, {
        method: "PATCH",
        body: { ...values, scale_verified: true },
      });
      setSheet(s);
      setItems(await api<TakeoffItem[]>(`/sheets/${sheetId}/items${OF_TRADE}`));
      return true;
    } catch (reason) {
      setError((reason as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  /** Set scale: the line the estimator drew is asked for its real length in the app's own box, not the browser's. */
  function calibrate(pixelLength: number) {
    setAsk({ kind: "calibrate", pixels: pixelLength });
  }
  async function applyCalibration(pixelLength: number, answer: string): Promise<string | null> {
    const feet = parseFeet(answer);
    if (!feet) return `"${answer}" is not a length. Type it like 10'  or  12'6"  or  24.5.`;
    const ok = await updateScale({ pixels_per_foot: pixelLength / feet, scale_text: `Calibrated (${answer})`, scale_source: "calibrated" });
    if (ok) setTool("select");
    return ok ? null : "The scale could not be saved. Try again.";
  }

  const totals = useMemo(() => {
    const m = new Map<string, { q: number; n: number }>();
    for (const it of items) {
      const t = m.get(it.classification_id) || { q: 0, n: 0 };
      const c = classes.find((x) => x.id === it.classification_id);
      t.q += c ? netOf(c, it) : it.quantity || 0;
      t.n += 1;
      m.set(it.classification_id, t);
    }
    return m;
  }, [items, classes]);

  const idx = sheets.findIndex((s) => s.id === sheetId);
  const presetValue = sheet && sheet.scale_source !== "calibrated"
    ? SCALE_PRESETS.find((p) => sheet.pixels_per_foot && Math.abs(p.inchesPerFoot * sheet.dpi - sheet.pixels_per_foot) < 0.01)?.label || ""
    : "";

  const sel = items.find((it) => it.id === selectedId) || null;
  const selClass = sel ? classes.find((c) => c.id === sel.classification_id) : undefined;

  // Draw more of a condition, from the tree or the assemblies list.
  const drawMore = (c: Classification) => {
    showTypes([c.id], true);
    if (c.name === SEGMENT_NAME) chooseTool("segment");
    else chooseClass(c);
  };

  /** Read this plan's rooms and finishes. Nothing is added until the estimator accepts them. */
  async function findRooms() {
    if (!sheet || jobRef.current) return;
    if (!sheet.scale_verified || !sheet.pixels_per_foot) { setError("Verify this plan's scale first."); return; }
    const controller = new AbortController(); // this run's own: once aborted, nothing of it reaches the screen
    jobRef.current = controller;
    const startedAt = Date.now();
    setJob({ step: "", done: 0, total: 0, startedAt });
    setError("");
    setNotice("");
    try {
      const found = await analyzeSheet(TRADE, sheet.id, controller.signal, (p) => { if (!controller.signal.aborted) setJob({ ...p, startedAt }); });
      if (controller.signal.aborted) return;
      if (!found.rooms.length) { setError(found.warnings[0] || "No closed rooms were found on this plan."); return; }
      setAnalysis(found);
      chooseTool("select"); // so an outline can be clicked and adjusted straight away
      // Rooms the reading is unsure of start unticked: the estimator ticks them after looking.
      // On a page that is not the finish plan nothing starts ticked, so one floor is not counted from two drawings.
      const sure = finishPlanElsewhere(found, sheet.page_index).length ? [] : found.rooms.filter((r) => r.confidence >= 0.45 && (r.floor_key || r.base));
      setPicked(new Set(sure.map((r) => r.index)));
      setRightTab("takeoff");
      setShowSide(true);
    } catch (e) {
      if (!controller.signal.aborted) setError((e as Error).message);
    } finally {
      if (jobRef.current === controller) { jobRef.current = null; setJob(null); }
    }
  }
  async function addRooms() {
    if (!analysis || !sheet) return;
    const rooms = analysis.rooms.filter((r) => picked.has(r.index));
    if (!rooms.length) return;
    setBusy(true);
    try {
      const done = await api<{ items: TakeoffItem[]; skipped: number }>(`/trades/${TRADE}/sheets/${sheet.id}/apply`, {
        method: "POST", body: { rooms, tile_height_ft: tileHeight ? Number(tileHeight) : null },
      });
      setItems((xs) => [...xs, ...done.items]);
      recordCreate("rooms", done.items);
      setAnalysis(null);
      setClasses(await api<Classification[]>(`/projects/${projectId}/classifications${OF_TRADE}`));
      say(`${done.items.length} pieces added. Undo takes them away.${done.skipped ? ` ${done.skipped} rooms already had a floor and were left as they are.` : ""}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const proposals = useMemo(() => proposalItems(analysis, picked, sheetId), [analysis, picked, sheetId]);
  const toolAction = (id: string, label: string, key: string, icon: RibbonAction["icon"], t: Tool, hint: string, disabled?: boolean): RibbonAction =>
    ({ id, label, key, icon, hint, disabled, on: tool === t, run: () => chooseTool(t) });
  const straightAction: RibbonAction = { id: "straight", label: "Straight", key: "O", icon: "ortho", on: ortho, run: () => setOrtho((v) => !v),
    hint: "Every new line is drawn straight (horizontal or vertical)" };
  const reportActions: RibbonAction[] = [
    { id: "r-excel", label: "Takeoff Excel", icon: "excel", run: () => void download(`/projects/${projectId}/export.xlsx${OF_TRADE}`, "flooring_takeoff.xlsx"), hint: "Download the takeoff as an Excel file" },
    { id: "r-csv", label: "Takeoff CSV", icon: "list", run: () => void download(`/projects/${projectId}/export.csv${OF_TRADE}`, "flooring_takeoff.csv"), hint: "One row per condition, for estimating software" },
    { id: "r-pdf", label: "Plans PDF", icon: "pdf", disabled: true, run: () => undefined, hint: "The flooring marked-up PDF is not built yet. Excel and CSV are ready." },
    { id: "print", label: "Print", icon: "print", run: () => window.print(), hint: "Print this plan (your browser's print dialog)" },
    { id: "email", label: "Email job", icon: "mail", run: emailJob, hint: "Open an email with the counted quantities. Nothing is sent or attached." },
  ];
  // The three menus of the header. Every action of the viewer is in one of them.
  const menus: RibbonTab[] = [
    { name: "Project", groups: [
      { name: "Project", actions: [
        { id: "to-project", label: "Project page", icon: "back", hint: "Back to the project and its plans", run: () => router.push(`/projects/${projectId}`) },
        { id: "new-project", label: "New project", icon: "plus", hint: "Start a new project", run: () => router.push("/projects?new=1") },
        { id: "open-project", label: "Open project", icon: "folder", hint: "Open another project", run: () => router.push("/projects") },
        { id: "back", label: "Back", icon: "back", hint: "Go back to the page you were on", run: () => router.back() },
        { id: "forward", label: "Forward", icon: "next", hint: "Go forward again", run: () => router.forward() },
      ] },
      { name: "Settings", actions: [
        { id: "s-theme", label: darkTheme ? "Light theme" : "Dark theme", icon: "gear", run: flipTheme, hint: "Switch between the light and the dark theme" },
        { id: "help", label: "Shortcuts", key: "?", icon: "help", run: () => setHelpOpen(true), hint: "Every tool and its key" },
        { id: "digitizer", label: "Digitizer", icon: "record", disabled: true, run: () => undefined, hint: "No digitizer is connected to Contractors List. Trace with the mouse instead." },
        { id: "plugins", label: "Plugins", icon: "plug", disabled: true, run: () => undefined, hint: "Contractors List has no plugins installed yet" },
      ] },
    ] },
    { name: "Plans", groups: [
      { name: "Plans", actions: [
        { id: "gallery", label: "All plans", icon: "sheets", on: galleryOpen, run: () => setGalleryOpen(true), hint: "See all the plans of this project and open one" },
        { id: "close-plan", label: "Close plan", icon: "close", run: () => closeTab(sheetId), hint: "Close this plan's tab" },
        { id: "m-verify", label: "Verify scale", icon: "check", disabled: locked || !sheet?.pixels_per_foot, run: () => updateScale(), hint: "Confirm the scale for this floor" },
        { id: "m-compare", label: "Compare revisions", icon: "sheets", run: () => router.push(`/projects/${projectId}/compare`), hint: "See what changed between two revisions of a plan" },
        { id: "overlay", label: "Overlay", icon: "layers", on: overlayId !== null, run: () => setOverlayOpen(true), hint: "Draw another plan under this one. Only shown here; nothing is changed." },
      ] },
      { name: "View", actions: [
        { id: "v-zoom-in", label: "Zoom in", key: "+", icon: "plus", run: () => setZoomSignal({ n: Date.now(), factor: 1.25 }), hint: "Zoom in on the sheet" },
        { id: "v-zoom-out", label: "Zoom out", key: "-", icon: "minus", run: () => setZoomSignal({ n: Date.now(), factor: 0.8 }), hint: "Zoom out" },
        { id: "v-fit", label: "Fit page", key: "0", icon: "fit", run: () => setFitSignal((n) => n + 1), hint: "Show the whole sheet" },
        toolAction("v-zoom-tool", "Zoom tool", "Z", "zoom", "zoom", "Click to zoom in, Alt+click to zoom out"),
        toolAction("pan", "Hand", "H", "pan", "pan", "Drag to move around the sheet"),
        { id: "v-panel", label: "Takeoff panel", key: "P", icon: "panel", on: showSide, run: () => setShowSide((v) => !v), hint: "Show or hide the right panel" },
      ] },
      { name: "Markup", actions: [
        { id: "mark-color", label: `Colour: ${MARK_COLORS[markIdx].name}`, icon: "paint", run: () => setMarkIdx((i) => (i + 1) % MARK_COLORS.length), hint: "Markup colour: click to change it to the next colour" },
        toolAction("markup-pen", "Pen", "U", "pen", "pen", "Draw a line on the plan. Double-click to finish."),
        toolAction("highlighter", "Highlighter", "Y", "highlight", "highlight", "Highlight a rectangle of the plan: click two opposite corners"),
        toolAction("note", "Note", "N", "chat", "note", "Put a note on the plan: click where it goes, then type it"),
        { id: "image", label: "Image", icon: "picture", run: () => imageInput.current?.click(), hint: "Put a picture from this computer on the plan (up to 2 MB)" },
      ] },
    ] },
    { name: "Assemblies", groups: [
      { name: "Takeoff", actions: [
        toolAction("linear", "Trace", "L", "wall", "linear", "Trace wall base, a transition strip or wall tile; double-click to finish"),
        toolAction("rectangle", "Rectangle", "R", "rect", "rect", "Two opposite corners measure a rectangular area"),
        toolAction("area", "Area", "A", "area", "area", "Click the corners of an area; double-click to close"),
        toolAction("single-click", "Fill floor", "F", "fill", "fill", "Click inside a closed room to measure its floor"),
        toolAction("count", "Count", "C", "count", "count", "Click each item to count it"),
        { id: "rooms", label: "Find rooms", icon: "search", disabled: locked || finding, run: () => void findRooms(), hint: "Read this plan's rooms and finishes for you to check" },
        { id: "new-section", label: "New section", icon: "plus", run: () => setAsk({ kind: "section" }), hint: "Start a new area condition with its own name" },
      ] },
      { name: "Edit", actions: [
        { id: "undo", label: "Undo", key: "Ctrl+Z", icon: "undo", disabled: !undoStack.current.length, run: () => step("undo"), hint: "Undo the last change" },
        { id: "redo", label: "Redo", key: "Ctrl+Shift+Z", icon: "redo", disabled: !redoStack.current.length, run: () => step("redo"), hint: "Redo the change you undid" },
        straightAction,
        toolAction("select", "Select", "V", "select", "select", "Click a piece to select it. Drag its corners to resize or reshape."),
        toolAction("cutout", "Cutout", "X", "cutout", "cutout", "Cut a hole (shaft, column) out of the selected area"),
        { id: "copy", label: "Copy", key: "Ctrl+C", icon: "copy", disabled: !selectedId, run: copySelected, hint: "Copy the selected piece" },
        { id: "paste", label: "Paste", key: "Ctrl+V", icon: "paste", disabled: !clipboard, run: () => void pasteItem(), hint: "Paste the copied item a little way off" },
        { id: "duplicate", label: "Duplicate", key: "Ctrl+D", icon: "copy", disabled: !selectedId, run: () => selectedId && void pasteItem(selectedId), hint: "Make a copy of the selected item next to it" },
        { id: "delete", label: "Delete", key: "Del", icon: "trash", disabled: !selectedId && !selectedMarkupId, run: deleteSelected, hint: "Delete the selected piece or markup (Undo brings it back)" },
      ] },
      { name: "Size", actions: [
        { id: "resize-to", label: "Resize", icon: "resize", disabled: !selectedId, run: resizeTo, hint: "Resize the selected piece to a percent" },
        { id: "bigger", label: "Bigger", key: "]", icon: "plus", disabled: !selectedId, run: () => void resizeSelected(1.1), hint: "Make the selected item 10% bigger" },
        { id: "smaller", label: "Smaller", key: "[", icon: "minus", disabled: !selectedId, run: () => void resizeSelected(1 / 1.1), hint: "Make the selected item 10% smaller" },
      ] },
    ], extra: (
      <div className="mb-asm">
        <span className="mb-name">Flooring conditions · {classes.length}</span>
        {classes.length === 0 && <p>No conditions yet. Add one in the right panel.</p>}
        <ul>
          {classes.map((c) => (
            <li key={c.id}>
              <button type="button" onClick={() => drawMore(c)} title={`Draw ${c.name}`}>
                <i style={{ background: c.color }} /><b>{c.name}</b><span>{unitOf(c, types)}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    ) },
    { name: "Takeoff", current: true, hint: "You are on the takeoff (this plan)", run: () => undefined },
    { name: "Estimate", disabled: true, hint: "Cost estimating is not part of this app yet" },
    { name: "Quantities", on: listOpen, hint: "Show or hide the quantity list under the plan", run: () => setListOpen((v) => !v) },
    { name: "BOQ", hint: "The project's bill of quantities and its exports", run: () => router.push(`/projects/${projectId}?tab=summary`) },
    { name: "Reports", plain: true, hint: "Download the takeoff, print or email it", groups: [{ name: "Reports", actions: reportActions }] },
    { name: "Analytics", hint: "All projects with their numbers", run: () => router.push("/projects") },
  ];
  const openPlan = (id: string) => {
    const s = sheets.find((x) => x.id === id);
    if (s) addTab(projectId, { sheetId: id, label: `${s.number} ${s.title || ""}`.trim() });
    router.push(sheetHref(projectId, id, TRADE));
  };
  const overlaySheet = sheets.find((s) => s.id === overlayId && s.id !== sheetId) || null;
  const overlayUrl = useApiImage(overlaySheet ? `/sheets/${overlaySheet.id}/image` : null);
  const firstImage = useRef(true);
  useEffect(() => {
    if (firstImage.current) { firstImage.current = false; return; }
    if (!cleanBusy) return;
    const t = setTimeout(() => setCleanBusy(null), 700); // the picture has arrived; leave a moment for it to be drawn
    return () => clearTimeout(t);
  }, [imageUrl]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (imageFailed) setCleanBusy(null); }, [imageFailed]);
  useEffect(() => {
    if (!cleanBusy) return;
    const t = setTimeout(() => setCleanBusy(null), 60000); // never hold the screen for long
    return () => clearTimeout(t);
  }, [cleanBusy]);

  return (
    <div className="viewer-shell">
      {cleanBusy && (
        <div className="clean-pop" role="status" aria-live="polite">
          <span className="clean-pop-ring" aria-hidden="true" />
          <span>{cleanBusy}</span>
        </div>
      )}
      <ProcessingPopup projectId={projectId} modal onDone={setPlanReady}>
        <ViewerHeader projectId={projectId} tabs={menus} onSearch={findPlan} onHelp={() => setHelpOpen(true)} />
      </ProcessingPopup>

      <PlanBar projectId={projectId} sheet={sheet} activeId={sheetId} tabs={tabs} onClose={closeTab}
        clean={cleanView} onClean={() => { setCleanBusy(cleanView ? "Bringing back the original…" : "Cleaning the plan…"); setCleanView((v) => !v); setFitSignal((n) => n + 1); }}
        onAddPlan={() => setGalleryOpen(true)}
        canUndo={undoStack.current.length > 0} canRedo={redoStack.current.length > 0}
        onUndo={() => step("undo")} onRedo={() => step("redo")}
        onShare={() => {
          const link = window.location.href;
          navigator.clipboard?.writeText(link)
            .then(() => say("Link to this plan copied."))
            .catch(() => say(`Copy this link: ${link}`));
        }}
        exports={reportActions.filter((a) => a.id.startsWith("r-"))} />

      <ToolsBar tool={tool} onChoose={chooseTool} locked={locked}
        ortho={ortho} onOrtho={() => setOrtho((v) => !v)}
        snapPoints={snapPoints} onSnapPoints={() => setSnapPoints((v) => !v)}
        grid={showGrid} onGrid={() => setShowGrid((v) => !v)}
        snapGrid={snapGrid} onSnapGrid={() => setSnapGrid((v) => !v)}
        onAutoCount={() => void findRooms()} autoCountDisabled={locked || finding || !sheet?.scale_verified}
        hints={BAR_HINTS} auto={{ label: "Find Rooms", title: "Read this plan's rooms and finishes for you to check", disabledTitle: "Verify the scale first" }}
        scaleText={sheet?.pixels_per_foot ? sheet.scale_text || "Custom" : "Not set"} presetValue={presetValue}
        onPreset={(label) => {
          const p = SCALE_PRESETS.find((x) => x.label === label);
          if (p && sheet) void updateScale({ pixels_per_foot: sheet.dpi * p.inchesPerFoot, scale_text: p.label, scale_source: "preset" });
        }}
        onVerify={() => updateScale()} verifyDisabled={locked || !sheet?.pixels_per_foot} />

      <input ref={imageInput} type="file" accept="image/*" hidden aria-hidden tabIndex={-1}
        onChange={(e) => { const f = e.target.files?.[0]; if (f) placePicture(f); e.target.value = ""; }} />
      <div className="viewer-body">
        {ask?.kind === "calibrate" && (
          <ValuePrompt title="Set the scale" message="You drew a line. What is its real length on the drawing?"
            placeholder={`10'-0"`} examples={[`10'`, `12'6"`, `24.5`]} submitLabel="Set scale"
            onCancel={() => setAsk(null)}
            onSubmit={(value) => {
              if (!parseFeet(value)) return `"${value}" is not a length. Type it like 10'  or  12'6"  or  24.5.`;
              const pixels = ask.pixels;
              void applyCalibration(pixels, value).then((error) => { if (!error) setAsk(null); else setError(error); });
              return null;
            }} />
        )}
        {ask?.kind === "note" && (
          <ValuePrompt title="Add a note" message="What should the note on the plan say?" placeholder="Check door swing"
            examples={["Check door swing", "Confirm fire rating"]} submitLabel="Add note"
            onCancel={() => setAsk(null)}
            onSubmit={(value) => {
              if (!value.trim()) return "Type the note text.";
              const at = ask.at;
              setAsk(null);
              void addMarkup({ kind: "note", points: [at], text: value.trim() });
              return null;
            }} />
        )}
        {ask?.kind === "section" && (
          <ValuePrompt title="New section" message="Name the new area condition. Its areas are drawn with the Area tool."
            placeholder="Entry mat" examples={["Entry mat", "Stair landing"]} submitLabel="Create section"
            onCancel={() => setAsk(null)}
            onSubmit={(value) => {
              if (!value.trim()) return "Type a name for the section.";
              setAsk(null);
              void createSection(value.trim());
              return null;
            }} />
        )}
        {ask?.kind === "resize" && (
          <ValuePrompt title="Resize the selected piece" message="What percent of its current size should it be? 120 is 20% bigger, 80 is 20% smaller."
            placeholder="110" examples={["110", "80", "150"]} initial="110" submitLabel="Resize"
            onCancel={() => setAsk(null)}
            onSubmit={(value) => {
              const percent = Number(value.replace("%", "").trim());
              if (!isFinite(percent) || percent <= 0) return "Type a percent, for example 120.";
              void resizeSelected(percent / 100);
              setAsk(null);
              return null;
            }} />
        )}
        {overlayOpen && (
          <OverlayDialog sheets={sheets} currentId={sheetId} value={overlayId} opacity={overlayOpacity}
            onPick={setOverlayId} onOpacity={setOverlayOpacity} onClose={() => setOverlayOpen(false)} />
        )}
        <div className="stage">
        <LeftPanel open={leftOpen} onOpen={setLeftOpen} tab={leftTab} onTab={setLeftTab}
          sheets={sheets} currentId={sheetId} onOpenPlan={openPlan} classes={classes} items={items}
          hidden={hidden} onShow={showTypes} locks={locks} wallTools={false}
          words={{ linear: "Lines", empty: "No conditions yet. Add one in the right panel." }}
          onLock={(id, lock) => setLocks((l) => { const n = new Set(l); if (lock) n.add(id); else n.delete(id); return n; })}
          selectedId={selectedId}
          onSelectItem={(id) => { setTool("select"); setSelectedId(id); setSelectedMarkupId(null); setRightTab("floors"); setShowSide(true); }}
          onHome={() => router.push("/home")} onGallery={() => setGalleryOpen(true)} seed={leftSeed} />
        {galleryOpen && (
          <PlanGallery sheets={sheets} currentId={sheetId} projectId={projectId} onClose={() => setGalleryOpen(false)} />
        )}
        {sheet && planReady ? (
          <Viewer
            imageUrl={imageUrl} fitBox={cleanView ? cleanBox : null}
            imageFailed={imageFailed}
            width={sheet.width}
            height={sheet.height}
            ppf={sheet.pixels_per_foot}
            items={[...proposals.items, ...items.filter((x) => !hidden.has(x.classification_id))]}
            classifications={proposals.items.length ? [...classes, ...proposals.conditions] : classes}
            cornerDots
            active={active}
            tool={tool}
            selectedId={selectedId}
            onSelect={(id) => { if (id && locks.has(items.find((x) => x.id === id)?.classification_id || "")) return; setSelectedId(id); setSelectedMarkupId(null); }}
            onCreate={createItem}
            onDelete={deleteItem}
            onCalibrate={calibrate}
            fitSignal={fitSignal}
            ortho={ortho}
            snapPoints={snapPoints}
            grid={showGrid}
            snapGrid={snapGrid}
            wallOverlays={[]}
            hints={HINTS}
            onWallMenu={(id, x, y, at) => {
              if (isProposal(id)) return;
              setSelectedId(id);
              setSelectedMarkupId(null);
              setStageMenu(null);
              setItemMenu({ id, x, y, at });
            }}
            onStageMenu={(x, y, at) => { setItemMenu(null); setStageMenu({ x, y, at }); }}
            onFloor={createFloor}
            onNotice={setError}
            fillAt={fillAt}
            zoomSignal={zoomSignal}
            onCursor={setCursorAt}
            onZoom={setZoomScale}
            showDetections={false}
            showAnnotations={false}
            selectedWallId={null}
            marker={marker}
            onUpdate={(id, patch) => {
              if (!isProposal(id)) { void updateItem(id, patch); return; }
              if (patch.points && sheet?.pixels_per_foot) {
                const ppf = sheet.pixels_per_foot, points = patch.points;
                setAnalysis((was) => was && reshape(was, proposalIndex(id), points, ppf));
              }
            }}
            onCutout={cutout}
            markups={markups}
            selectedMarkupId={selectedMarkupId}
            onMarkupSelect={(id) => { setSelectedMarkupId(id); setSelectedId(null); }}
            onMarkup={markDrawn}
            onDeleteMarkup={(id) => void deleteMarkup(id)}
            markColor={markColor}
            overlay={overlaySheet && overlayUrl ? { url: overlayUrl, width: overlaySheet.width, height: overlaySheet.height, opacity: overlayOpacity / 100 } : null}
          />
        ) : (
          <div className="canvas-wrap">
            {planReady === false
              ? <p className="small muted" role="status" style={{ padding: 24 }}>This floor plan opens when the processing of its PDF is done. Progress is in the popup.</p>
              : <PlanLoading failed={sheetFailed} />}
          </div>
        )}
        {sheet && !sheet.pixels_per_foot && (
          <div className="scale-banner" role="status"><Icon name="alert" size={16} />This sheet has no scale. Pick one from the scale menu or use Calibrate.</div>
        )}
        <FloatTools tool={tool} onTool={chooseTool} layersOpen={leftOpen && leftTab === "layers"}
          onLayers={() => { if (leftOpen && leftTab === "layers") setLeftOpen(false); else { setLeftTab("layers"); setLeftOpen(true); } }}
          overlayOn={overlayId !== null} onOverlay={() => setOverlayOpen(true)}
          colour={markColor} onColour={() => setMarkIdx((i) => (i + 1) % MARK_COLORS.length)}
          onFit={() => setFitSignal((n) => n + 1)} />
        <ViewBar tool={tool} onTool={chooseTool} index={idx} count={sheets.length}
          onPrev={() => idx > 0 && openPlan(sheets[idx - 1].id)} onNext={() => idx >= 0 && idx < sheets.length - 1 && openPlan(sheets[idx + 1].id)}
          percent={Math.round(zoomScale * 100)} onZoomTo={(p) => setZoomSignal({ n: Date.now(), to: p / 100 })}
          onZoomBy={(factor) => setZoomSignal({ n: Date.now(), factor })} onFit={() => setFitSignal((n) => n + 1)} onGallery={() => setGalleryOpen((v) => !v)}
          canAct={!!selectedId || !!selectedMarkupId} onComment={() => chooseTool("note")} onErase={deleteSelected} onResize={resizeTo} />
        </div>

        {itemMenu && (() => {
          const id = itemMenu.id;
          const entries: MenuEntry[] = [
            { label: "Copy", icon: "copy" as const, shortcut: "Ctrl+C", onClick: copySelected },
            { label: "Duplicate", icon: "paste" as const, shortcut: "Ctrl+D", onClick: () => void pasteItem(id) },
            { divider: true as const },
            { label: "Bigger 10%", icon: "plus" as const, shortcut: "]", onClick: () => void resizeSelected(1.1) },
            { label: "Smaller 10%", icon: "minus" as const, shortcut: "[", onClick: () => void resizeSelected(1 / 1.1) },
            { label: "Resize to…", icon: "resize" as const, onClick: resizeTo },
            { divider: true as const },
            { label: "Fill floor here", icon: "fill" as const, shortcut: "F", hint: "Fill and measure the room this piece is in", onClick: () => setFillAt({ n: Date.now(), at: itemMenu.at, near: true }) },
            { divider: true as const },
            { label: "Delete", icon: "trash" as const, shortcut: "Del", danger: true, onClick: () => void deleteItem(id) },
          ];
          return <ContextMenu x={itemMenu.x} y={itemMenu.y} entries={entries} onClose={() => setItemMenu(null)} />;
        })()}

        {stageMenu && (
          <ContextMenu x={stageMenu.x} y={stageMenu.y} onClose={() => setStageMenu(null)} entries={[
            { label: "Fill floor here", icon: "fill", shortcut: "F", hint: "Fill and measure the room around this point", onClick: () => setFillAt({ n: Date.now(), at: stageMenu.at, near: true }) },
            { divider: true },
            { label: "Trace a line", icon: "wall", shortcut: "L", onClick: () => chooseTool("linear") },
            { label: "Draw an area", icon: "area", shortcut: "A", onClick: () => chooseTool("area") },
            { label: "Ruler", icon: "measure", shortcut: "M", onClick: () => chooseTool("measure") },
            { divider: true },
            { label: "Paste here", icon: "paste", shortcut: "Ctrl+V", disabled: !clipboard, onClick: () => void pasteItem(undefined, stageMenu.at) },
            { divider: true },
            { label: "Zoom in", icon: "plus", onClick: () => setZoomSignal({ n: Date.now(), factor: 1.25 }) },
            { label: "Zoom out", icon: "minus", onClick: () => setZoomSignal({ n: Date.now(), factor: 0.8 }) },
            { label: "Fit the sheet", icon: "fit", shortcut: "0", onClick: () => setFitSignal((n) => n + 1) },
          ]} />
        )}
        {notice && <div className="toast-info" role="status">{notice}</div>}

        {helpOpen && <ShortcutsDialog onClose={() => setHelpOpen(false)} />}

        {error && (
          <div className="toast-error" role="alert">
            <Icon name="alert" size={16} className="muted" />
            <span style={{ flex: 1 }}>{error}</span>
            <button className="ghost icon small" onClick={() => setError("")} aria-label="Dismiss"><Icon name="close" size={14} /></button>
          </div>
        )}

        <button type="button" className={`side-arrow ${showSide ? "open" : ""}`} onClick={() => setShowSide((v) => !v)} aria-expanded={showSide}
          title={showSide ? "Close the takeoff panel (P)" : "Open the takeoff panel (P)"} aria-label={showSide ? "Close the takeoff panel" : "Open the takeoff panel"}><i aria-hidden="true" /></button>
        <FlooringRightPanel open={showSide} tab={rightTab} onTab={setRightTab} sheet={sheet} locked={locked} finding={finding}
          items={items} classes={classes} types={types} hidden={hidden} onShow={showTypes} selectedId={selectedId}
          onFindRooms={() => void findRooms()}
          review={analysis ? (
            <FlooringReview analysis={analysis} elsewhere={sheet ? finishPlanElsewhere(analysis, sheet.page_index) : []} selected={selectedId && isProposal(selectedId) ? proposalIndex(selectedId) : null} picked={picked} onPick={setPicked} tileHeight={tileHeight} onTileHeight={setTileHeight}
              tileHeights={setup?.wall_tile_heights || []} busy={busy} onAdd={() => void addRooms()} onClose={() => setAnalysis(null)} />
          ) : null}
          onVerifyScale={() => updateScale()}
          onPresetScale={(label) => {
            const p = SCALE_PRESETS.find((x) => x.label === label);
            if (p && sheet) void updateScale({ pixels_per_foot: sheet.dpi * p.inchesPerFoot, scale_text: p.label, scale_source: "preset" });
          }}
          onCalibrate={() => chooseTool("calibrate")}
          onWaste={(c, percent) => void setWaste(c, percent)}
          onDelete={(id) => void deleteItem(id)}
          conditions={<FlooringConditions types={types} tileHeights={setup?.wall_tile_heights || []} conditions={classes}
            activeId={activeId} busy={busy} onAdd={addCondition} onPick={drawMore} onDelete={removeCondition} onEdit={(c, body) => void editCondition(c, body)} />}
          floorsTree={sheet ? (
            <FlooringTree sheets={sheets} floors={floors} classes={classes} currentId={sheetId} items={items} hidden={hidden}
              onShow={showTypes} onColor={(id, color) => void setTypeColor(id, color)} onDraw={drawMore} onOpenPlan={openPlan}
              open={folders} onToggle={(key, value) => setFolders((f) => ({ ...f, [key]: value }))} selectedId={selectedId}
              onSelectPiece={(id) => { setTool("select"); setSelectedId(id); }} onRemovePiece={(id) => void deleteItem(id)} />
          ) : null} />
      </div>

      <QuantityDrawer floors={floors} classes={classes} currentId={sheetId} hidden={hidden} onShow={showTypes} open={listOpen} onOpen={setListOpen} onOpenPlan={openPlan}
        words={{ linear: "Lines", type: "Condition", empty: "Nothing is measured yet. Add a condition, draw it, and its quantities appear here." }}
        onExport={(kind) => void download(`/projects/${projectId}/export.${kind}${OF_TRADE}`, `flooring_takeoff.${kind}`)} />

      {job && <TakeoffProgress progress={job} startedAt={job.startedAt} onClose={stopFinding} />}

      <footer className="statusbar" aria-live="polite">
        {planReady === false && <span className="small muted">Scale and takeoff start when the processing is done.</span>}
        <span className="scale-ctl">
          Scale:
          <b className="sb-scale">{sheet?.pixels_per_foot ? sheet.scale_text || "Custom" : "Not set"}</b>
          <button type="button" className="small" disabled={locked} onClick={() => chooseTool("calibrate")} title="Click two ends of a known length (K)">
            <Icon name="calibrate" size={13} /> Calibrate
          </button>
        </span>
        <span className="sb-sep" aria-hidden="true" />
        <span>Sheet {idx + 1} of {sheets.length}</span>
        <span className="sb-sep" aria-hidden="true" />
        <span>{items.length} elements</span>
        {sheet && !sheet.pixels_per_foot && <span className="sb-warn"><Icon name="alert" size={13} /> No scale. Use Calibrate or Pick from Scale.</span>}
        {sheet && sheet.pixels_per_foot && !sheet.scale_verified && <span className="sb-warn"><Icon name="alert" size={13} /> Scale not verified yet.</span>}
        <span className="spacer" />
        <span>Cursor: X: <b>{cursorAt && sheet?.pixels_per_foot ? `${(cursorAt[0] / sheet.pixels_per_foot).toFixed(2)} ft` : "–"}</b></span>
        <span>Y: <b>{cursorAt && sheet?.pixels_per_foot ? `${(cursorAt[1] / sheet.pixels_per_foot).toFixed(2)} ft` : "–"}</b></span>
        <span>Length: <b>{sel && selClass && sel.kind === "linear" ? quantityText(selClass, netOf(selClass, sel)) : "–"}</b></span>
        <span>Area: <b>{sel && selClass && (sel.kind === "area" || selClass.tag === "wall_tile") ? quantityText(selClass, netOf(selClass, sel)) : "–"}</b></span>
      </footer>
    </div>
  );
}

/** The keys of the viewer, by tool and by action. Escape and the X close it. */
function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  const box = usePopup<HTMLDivElement>(onClose);
  return (
    <div className="po-backdrop" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts" onClick={onClose}>
      <div ref={box} tabIndex={-1} className="po-card" style={{ textAlign: "left", justifyItems: "stretch" }} onClick={(e) => e.stopPropagation()}>
        <button type="button" className="ghost icon small popup-x" onClick={onClose} aria-label="Close" title="Close (Esc)"><Icon name="close" size={14} /></button>
        <h2>Tools and shortcuts</h2>
        <ul className="help-list">
          {ALL_TOOLS.map((t) => <li key={t.id}><kbd>{t.key.toUpperCase()}</kbd> <b>{t.id === "linear" ? "Trace" : t.label}</b> <span className="muted">{BAR_HINTS[t.id] ?? t.hint}</span></li>)}
          <li><kbd>Ctrl+C</kbd> <kbd>Ctrl+V</kbd> <b>Copy and paste</b> <span className="muted">the selected piece</span></li>
          <li><kbd>Ctrl+D</kbd> <b>Duplicate</b></li>
          <li><kbd>G</kbd> <b>Segment</b> <span className="muted">a measured line with no condition of its own</span></li>
          <li><kbd>U</kbd> <b>Markup pen</b> <kbd>Y</kbd> <b>Highlighter</b> <kbd>N</kbd> <b>Note</b> <span className="muted">drawn on the plan, kept with the plan</span></li>
          <li><kbd>Del</kbd> <span className="muted">also deletes the selected markup</span></li>
          <li><kbd>[</kbd> <kbd>]</kbd> <b>Smaller / bigger</b> <span className="muted">by 10%, about the middle of the selected piece</span></li>
          <li><kbd>Del</kbd> <b>Delete</b> <kbd>Ctrl+Z</kbd> <b>Undo</b> <kbd>Ctrl+Shift+Z</kbd> <b>Redo</b></li>
          <li><kbd>0</kbd> <b>Fit the sheet</b> <kbd>Space</kbd>+drag <b>move around</b> <kbd>Shift</kbd> <b>straight lines</b></li>
          <li><kbd>+</kbd> <kbd>-</kbd> <b>Zoom in / out</b></li>
          <li><kbd>O</kbd> <b>Straight lines on/off</b> <kbd>P</kbd> <b>Show or hide the panel</b></li>
          <li><b>Right-click</b> <span className="muted">a piece for copy and resize; the empty sheet for fill floor and paste</span></li>
        </ul>
        <button className="primary" onClick={onClose}>Close</button>
      </div>
    </div>
  );
}

/** Overlay: another plan drawn under this one, for comparing. Only shown here; nothing is changed. */
function OverlayDialog({ sheets, currentId, value, opacity, onPick, onOpacity, onClose }: {
  sheets: Sheet[]; currentId: string; value: string | null; opacity: number;
  onPick: (id: string | null) => void; onOpacity: (n: number) => void; onClose: () => void;
}) {
  const box = usePopup<HTMLDivElement>(onClose);
  return (
    <div className="po-backdrop" role="dialog" aria-modal="true" aria-label="Overlay another plan" onClick={onClose}>
      <div ref={box} tabIndex={-1} className="po-card" style={{ textAlign: "left", justifyItems: "stretch" }} onClick={(e) => e.stopPropagation()}>
        <button type="button" className="ghost icon small popup-x" onClick={onClose} aria-label="Close" title="Close (Esc)"><Icon name="close" size={14} /></button>
        <h2>Overlay another plan</h2>
        <p className="xs muted" style={{ margin: 0 }}>
          The chosen plan is drawn under this one from its top left corner, at its own size. It is only shown here; nothing is changed.
        </p>
        <div className="overlay-list" role="radiogroup" aria-label="Plans to overlay">
          <label className="check"><input type="radio" name="overlay" checked={value === null} onChange={() => onPick(null)} />
            <span>Off</span></label>
          {sheets.filter((s) => s.id !== currentId).map((s) => (
            <label key={s.id} className="check"><input type="radio" name="overlay" checked={value === s.id} onChange={() => onPick(s.id)} />
              <span>{s.number} {s.title}</span></label>
          ))}
        </div>
        <label className="xs muted">
          Strength{" "}
          <input type="range" min={10} max={70} value={opacity} onChange={(e) => onOpacity(Number(e.target.value))} aria-label="Overlay strength" />{" "}
          {opacity}%
        </label>
        <button className="primary" onClick={onClose}>Done</button>
      </div>
    </div>
  );
}
