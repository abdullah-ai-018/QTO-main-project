"use client";

import dynamic from "next/dynamic";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { MarkupKind, Tool, WallOverlay } from "@/components/viewer/Viewer";
import Icon from "@/components/layout/Icon";
import { flipTheme, useTheme } from "@/components/layout/ThemeToggle";
import PlanLoading from "@/components/viewer/PlanLoading";
import ContextMenu, { type MenuEntry } from "@/components/viewer/ContextMenu";
import { ALL_TOOLS } from "@/components/viewer/tools";
import ToolsBar from "@/components/viewer/ToolsBar";
import LeftPanel, { type LeftTab } from "@/components/viewer/LeftPanel";
import RightPanel, { type RightTab } from "@/components/viewer/RightPanel";
import ViewBar from "@/components/viewer/ViewBar";
import FloatTools from "@/components/viewer/FloatTools";
import { type RibbonAction, type RibbonTab } from "@/components/viewer/TopRibbon";
import ViewerHeader from "@/components/viewer/ViewerHeader";
import PlanGallery from "@/components/viewer/PlanGallery";
import TakeoffTree from "@/components/viewer/TakeoffTree";
import QuantityDrawer from "@/components/viewer/QuantityDrawer";
import QuantityCharts from "@/components/viewer/QuantityCharts";
import ValuePrompt from "@/components/viewer/ValuePrompt";
import { addTab, readTabs, writeTabs, type OpenTab } from "@/components/viewer/SheetTabs";
import PlanBar from "@/components/viewer/PlanBar";
import TagPicker, { type WallHeight } from "@/components/viewer/TagPicker";
import ProcessingPopup from "@/components/project/ProcessingPopup";
import WallHeightsPopup from "@/components/viewer/WallHeightsPopup";
import { SplitHeightsContext } from "@/components/viewer/TakeoffPanel";
import MaterialsPopup from "@/components/viewer/MaterialsPopup";
import WallBuildPopup, { type BuildSave } from "@/components/viewer/WallBuildPopup";
import { api, API_URL, useApiImage } from "@/lib/api";
import { formatQty, parseFeet, polylineLength, SCALE_PRESETS } from "@/lib/geometry";
import {
  applyToolOverrides,
  getTradeStudioConfig,
  roofConditionToClassification,
  roofDetailToOverlays,
  roofItemToTakeoffItem,
  roofPageToSheet,
  roofSummaryToSheetSummaries,
} from "@/lib/trades";
import { keysBelongToPopup } from "@/lib/keyboard";
import { usePopup } from "@/lib/popup";
import type {
  Classification,
  Kind,
  Point,
  Project,
  RoofAiStatus,
  RoofAssembly,
  RoofCalculationResult,
  RoofCondition,
  RoofDocumentPage,
  RoofLevel,
  RoofMarkingInterpret,
  RoofPageCategory,
  RoofPageDetail,
  RoofReviewIssue,
  RoofSheetSummary,
  RoofTakeoffItem,
  Sheet,
  SheetMarkup,
  TakeoffItem,
  Trade,
  WallBuildReply,
  WallPart,
  WallReviewAction,
  WallRunReply,
  SheetSummary,
  WallTakeoff,
  WallWorkflow,
  WorkflowWall,
} from "@/lib/types";
import "@/components/viewer/viewer-night.css";
import "@/components/viewer/viewer-studio.css";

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

export default function SheetViewerPage() {
  const { id: projectId, sheetId } = useParams<{ id: string; sheetId: string }>();
  const [trade, setTrade] = useState<Trade | null>(null);
  useEffect(() => {
    let live = true;
    api<Project>(`/projects/${projectId}`)
      .then((p) => { if (live) setTrade(p.trade || "drywall"); })
      .catch(() => { if (live) setTrade("drywall"); });
    return () => { live = false; };
  }, [projectId]);
  if (!trade) return <div className="canvas-wrap"><PlanLoading /></div>;
  return <SheetWorkspace key={`${projectId}:${sheetId}:${trade}`} projectId={projectId} sheetId={sheetId} trade={trade} />;
}

function SheetWorkspace({ projectId, sheetId, trade }: { projectId: string; sheetId: string; trade: Trade }) {
  const isRoofing = trade === "roofing";
  const studioCfg = getTradeStudioConfig(trade);
  const [roofDetail, setRoofDetail] = useState<RoofPageDetail | null>(null);
  const [roofLevels, setRoofLevels] = useState<RoofLevel[]>([]);
  const [roofAssemblies, setRoofAssemblies] = useState<RoofAssembly[]>([]);
  const [roofCalcs, setRoofCalcs] = useState<RoofCalculationResult[]>([]);
  const [roofIssues, setRoofIssues] = useState<RoofReviewIssue[]>([]);
  const [roofAiStatus, setRoofAiStatus] = useState<RoofAiStatus | null>(null);
  const [roofSuggestion, setRoofSuggestion] = useState<RoofMarkingInterpret | null>(null);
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
  const [workflow, setWorkflow] = useState<WallWorkflow | null>(null);
  const [workflowLoadError, setWorkflowLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [takeoff, setTakeoff] = useState<WallTakeoff | null>(null);
  const [pendingRun, setPendingRun] = useState<Point[] | null>(null);
  // The plan opens only when the whole processing of its PDF is done; the popup reports it (null until the first status).
  const [planReady, setPlanReady] = useState<boolean | null>(null);
  const gated = planReady !== true;
  const lastTag = useRef<string | null>(null);
  const pickedTag = useRef<string | null>(null); // chosen with + in the list: the next traced wall is offered as this type
  const [finding, setFinding] = useState(false); // rooms are being looked for
  const [rooms, setRooms] = useState<{ runId: string; found: { points: Point[]; area_sqft?: number }[] } | null>(null);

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
      window.location.assign(next ? `/projects/${projectId}/sheets/${next.sheetId}` : `/projects/${projectId}`);
    }
  }
  const asked = useRef<string | null>(null); // the wall the app itself asks the missing material for
  const [buildFor, setBuildFor] = useState<string | null>(null); // a wall whose materials should be asked now
  const [buildSide, setBuildSide] = useState<0 | 1>(0);
  const [showFor, setShowFor] = useState<string | null>(null); // a wall whose counted materials are shown (read only)
  const [heightsFor, setHeightsFor] = useState<string | null>(null); // a wall being split into heights
  const [wallMenu, setWallMenu] = useState<{ id: string; x: number; y: number; at: Point } | null>(null);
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
  const [selectedWallId, setSelectedWallId] = useState<string | null>(null);
  const [markups, setMarkups] = useState<SheetMarkup[]>([]);
  const [selectedMarkupId, setSelectedMarkupId] = useState<string | null>(null);
  const [markIdx, setMarkIdx] = useState(0);
  const markColor = MARK_COLORS[markIdx].hex;
  // The folder tree and the quantity list. What is hidden, and which folders and panels are open, are remembered for the
  // project, so they stay the same on every floor plan.
  const [floors, setFloors] = useState<SheetSummary[] | null>(null);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [folders, setFolders] = useState<Record<string, boolean>>({});
  const [elementSearch, setElementSearch] = useState("");
  const [listOpen, setListOpen] = useState(false);
  const viewKey = `cl-view:${projectId}`;
  const viewLoaded = useRef(false);
  const [overlayId, setOverlayId] = useState<string | null>(null);
  const [overlayOpacity, setOverlayOpacity] = useState(35);
  const [overlayOpen, setOverlayOpen] = useState(false);
  const [showMarks, setShowMarks] = useState(true);
  const darkTheme = useTheme() === "dark";
  const imageInput = useRef<HTMLInputElement>(null);
  const router = useRouter();
  const showDetections = true;
  const showAnnotations = true;
  const workflowPath = `/sheets/${sheetId}/wall-workflow`;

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
    // A hidden wall cannot stay selected: its handles would be on a line that is not drawn.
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
  const itemApi = isRoofing ? "/roofing/items" : "/items";
  const markupApi = isRoofing ? "/roofing/markups" : "/markups";
  const removeItems = async (ids: string[]) => {
    await Promise.all(ids.map((id) => api(`${itemApi}/${id}`, { method: "DELETE" })));
    setItems((xs) => xs.filter((x) => !ids.includes(x.id)));
    setSelectedId((sel) => (sel && ids.includes(sel) ? null : sel));
  };
  const restoreItems = async (ids: string[]) => {
    if (isRoofing) {
      const back = await Promise.all(ids.map((id) => api<RoofTakeoffItem>(`/roofing/items/${id}/restore`, { method: "POST" }).then(roofItemToTakeoffItem)));
      setItems((xs) => byOrder([...xs.filter((x) => !ids.includes(x.id)), ...back]));
      return;
    }
    const back = await Promise.all(ids.map((id) => api<TakeoffItem>(`/items/${id}/restore`, { method: "POST" })));
    setItems((xs) => byOrder([...xs.filter((x) => !ids.includes(x.id)), ...back]));
  };
  const refreshRoofingIntelligence = useCallback(async () => {
    if (!isRoofing) return;
    try {
      const [levels, assemblies, calcs, issues, aiStatus] = await Promise.all([
        api<RoofLevel[]>(`/roofing/projects/${projectId}/levels`),
        api<RoofAssembly[]>(`/roofing/projects/${projectId}/assemblies`),
        api<RoofCalculationResult[]>(`/roofing/pages/${sheetId}/calculations`),
        api<RoofReviewIssue[]>(`/roofing/projects/${projectId}/issues?page_id=${sheetId}`),
        api<RoofAiStatus>(`/roofing/projects/${projectId}/ai-status`),
      ]);
      setRoofLevels(levels);
      setRoofAssemblies(assemblies);
      setRoofCalcs(calcs);
      setRoofIssues(issues);
      setRoofAiStatus(aiStatus);
    } catch {
      /* secondary roofing context panels fail soft without blocking canvas */
    }
  }, [isRoofing, projectId, sheetId]);

  const interpretRoofMarking = useCallback(async (
    itemId: string,
    kind: Kind,
    toolName: string,
    points: Point[],
    conditionId?: string,
  ) => {
    if (!isRoofing) return;
    try {
      const suggestion = await api<RoofMarkingInterpret>(`/roofing/pages/${sheetId}/interpret-marking`, {
        method: "POST",
        body: { kind, tool: toolName, points, item_id: itemId, condition_id: conditionId },
      });
      setRoofSuggestion(suggestion);
      void refreshRoofingIntelligence();
    } catch {
      /* interpretation suggestion is advisory; never block drawing */
    }
  }, [isRoofing, refreshRoofingIntelligence, sheetId]);

  const patchItem = async (
    id: string,
    body: Partial<Snapshot> & {
      quantity_verified?: boolean;
      pitch?: string;
      level_id?: string | null;
      assembly_id?: string | null;
      scope?: "new" | "demo";
      edge_role?: string | null;
      parapet_height_ft?: number | null;
    },
  ) => {
    if (isRoofing) {
      const updated = await api<RoofTakeoffItem>(`/roofing/items/${id}`, {
        method: "PATCH",
        body: {
          ...(body.points !== undefined ? { points: body.points } : {}),
          ...(body.holes !== undefined ? { holes: body.holes } : {}),
          ...(body.classification_id !== undefined ? { condition_id: body.classification_id } : {}),
          ...(body.pitch !== undefined ? { pitch: body.pitch } : {}),
          ...(body.level_id !== undefined ? { level_id: body.level_id } : {}),
          ...(body.assembly_id !== undefined ? { assembly_id: body.assembly_id } : {}),
          ...(body.scope !== undefined ? { scope: body.scope } : {}),
          ...(body.edge_role !== undefined ? { edge_role: body.edge_role } : {}),
          ...(body.parapet_height_ft !== undefined ? { parapet_height_ft: body.parapet_height_ft } : {}),
        },
      });
      const adapted = roofItemToTakeoffItem(updated);
      setItems((xs) => xs.map((x) => (x.id === id ? adapted : x)));
      void refreshRoofingIntelligence();
      return adapted;
    }
    const it = await api<TakeoffItem>(`/items/${id}`, { method: "PATCH", body });
    setItems((xs) => xs.map((x) => (x.id === id ? it : x)));
    return it;
  };
  /** A wall may have been double traced since it was drawn or pasted (also by a teammate): its second face goes with it. */
  const withSecondFaces = async (ids: string[]) => {
    if (isRoofing) return ids;
    const all = await api<TakeoffItem[]>(`/sheets/${sheetId}/items`);
    const faces = all.filter((x) => ids.includes(x.evidence?.twin_of || "") && !ids.includes(x.id));
    return [...ids, ...faces.map((x) => x.id)];
  };
  const recordCreate = (label: string, created: TakeoffItem[]) => {
    const ids = created.map((c) => c.id);
    if (!ids.length) return;
    // What was just drawn is shown, even if its wall type was hidden.
    setHidden((h) => (created.some((c) => h.has(c.classification_id)) ? new Set([...h].filter((id) => !created.some((c) => c.classification_id === id))) : h));
    let removed = ids; // what the last undo took away, so redo brings the same pair back
    record({ label, undo: async () => { removed = await withSecondFaces(ids); await removeItems(removed); }, redo: () => restoreItems(removed) });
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

  async function verifyQuantity(id: string, verified: boolean) {
    const before = items.find((item) => item.id === id);
    if (!before || before.quantity === null) return;
    setItems((all) => all.map((item) => item.id === id ? {
      ...item,
      evidence: { ...(item.evidence || { source: "manual" }), quantity_review: { verified, by: "You", at: new Date().toISOString() } },
    } : item));
    try {
      await patchItem(id, { quantity_verified: verified });
    } catch (e) {
      setItems((all) => all.map((item) => item.id === id ? before : item));
      setError((e as Error).message);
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
    if (!source) {
      if (!sourceId && clipboard) say("The item you copied was deleted. Copy another one first.");
      return;
    }
    const step = sourceId ? 1 : pasteStep + 1;
    const dx = at ? at[0] - source.points[0][0] : 30 * step;
    const dy = at ? at[1] - source.points[0][1] : 30 * step;
    try {
      const copy = isRoofing
        ? roofItemToTakeoffItem(await api<RoofTakeoffItem>(`${itemApi}/${source.id}/duplicate`, { method: "POST", body: { dx, dy } }))
        : await api<TakeoffItem>(`/items/${source.id}/duplicate`, { method: "POST", body: { dx, dy } });
      setItems((xs) => [...xs, copy]);
      setSelectedId(copy.id);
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
    setAsk({ kind: "resize" });
  }

  /** Fill floor: an area of its own "Floor" condition, light-coloured, made from the outline of a closed room. */
  async function createFloor(points: Point[]) {
    if (!sheet) return;
    try {
      if (isRoofing) {
        let cond = classes.find((c) => c.kind === "area");
        if (!cond) {
          cond = roofConditionToClassification(await api<RoofCondition>(`/roofing/projects/${projectId}/conditions`, {
            body: { name: "Roof Area", kind: "area", color: "#38bdf8" },
          }));
          setClasses((cs) => [...cs, cond!]);
        }
        const made = roofItemToTakeoffItem(await api<RoofTakeoffItem>(`/roofing/pages/${sheet.id}/items`, { body: { condition_id: cond.id, points } }));
        setItems((xs) => [...xs, made]);
        recordCreate("fill area", [made]);
        setTool("select");
        setSelectedId(made.id);
        return;
      }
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
      say(made.quantity !== null ? `Floor filled: ${formatQty("area", made.quantity)}` : "Floor filled. Set the scale to see its area.");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  /** Segment: a measured line that is not a wall. Kept under a "Segment" condition, made the first time it is needed. */
  async function createSegment(points: Point[]) {
    if (!sheet) return;
    try {
      if (isRoofing) {
        let cond = (active && active.kind === "linear" ? active : null)
          || classes.find((c) => c.kind === "linear" && /parapet|eave|perimeter|rake|edge/i.test(c.name))
          || classes.find((c) => c.kind === "linear");
        if (!cond) {
          cond = roofConditionToClassification(await api<RoofCondition>(`/roofing/projects/${projectId}/conditions`, {
            body: { name: "Roof Edge / Perimeter", kind: "linear", color: SEGMENT_COLOR },
          }));
          setClasses((cs) => [...cs, cond!]);
        }
        const created = await api<RoofTakeoffItem>(`/roofing/pages/${sheet.id}/items`, { body: { condition_id: cond.id, points } });
        const made = roofItemToTakeoffItem(created);
        setItems((xs) => [...xs, made]);
        recordCreate("perimeter", [made]);
        void interpretRoofMarking(created.id, "linear", "segment", points, cond.id);
        return;
      }
      let line = classes.find((c) => c.kind === "linear" && c.name === SEGMENT_NAME);
      if (!line) {
        line = await api<Classification>(`/projects/${projectId}/classifications`, {
          body: { name: SEGMENT_NAME, kind: "linear", color: SEGMENT_COLOR, layers: 0, include_framing: false },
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
      const made = isRoofing
        ? roofConditionToClassification(await api<RoofCondition>(`/roofing/projects/${projectId}/conditions`, {
            body: { name, kind: "area", color: "#8b5cf6" },
          }))
        : await api<Classification>(`/projects/${projectId}/classifications`, {
            body: { name, kind: "area", color: "#8b5cf6", layers: 0, include_framing: false },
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
    await Promise.all(ids.map((id) => api(`${markupApi}/${id}`, { method: "DELETE" })));
    setMarkups((xs) => xs.filter((x) => !ids.includes(x.id)));
    setSelectedMarkupId((sel) => (sel && ids.includes(sel) ? null : sel));
  }
  async function restoreMarkups(ids: string[]) {
    const back = await Promise.all(ids.map((id) => api<SheetMarkup>(`${markupApi}/${id}/restore`, { method: "POST" })));
    setMarkups((xs) => byTime([...xs.filter((x) => !ids.includes(x.id)), ...back]));
  }
  async function addMarkup(body: { kind: MarkupKind | "image"; points: Point[]; text?: string; data?: string }) {
    try {
      const made = await api<SheetMarkup>(isRoofing ? `/roofing/pages/${sheetId}/markups` : `/sheets/${sheetId}/markups`, { body: { ...body, color: markColor } });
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
      return t && t.n ? [`${c.tag ? `${c.tag} ` : ""}${c.name}: ${formatQty(c.kind, t.q)}`] : [];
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
    if (hit) { router.push(`/projects/${projectId}/sheets/${hit.id}`); return; }
    // Not a plan: look in what is on this plan (walls, areas, counts), then in the wall types of the project.
    const inItems = items.some((it) => { const c = classes.find((x) => x.id === it.classification_id); return `${c?.tag || ""} ${c?.name || ""}`.toLowerCase().includes(term); });
    const inTypes = classes.some((c) => `${c.tag} ${c.name}`.toLowerCase().includes(term));
    if (inItems || inTypes) setLeftSeed({ n: Date.now(), q: text.trim(), tab: inItems ? "elements" : "layers" });
    else say(`Nothing matches "${text.trim()}" in the plans, elements or takeoff.`);
  }

  function deleteSelected() {
    if (selectedId) void deleteItem(selectedId);
    else if (selectedMarkupId) void deleteMarkup(selectedMarkupId);
  }

  async function download(path: string, filename: string) {
    try {
      const reply = await fetch(`${API_URL}${path}`);
      if (!reply.ok) throw new Error(`Export failed (${reply.status}).`);
      const url = URL.createObjectURL(await reply.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  // The image of the plan is not asked for before the processing is done: opening a plan is the gate.
  const [cleanView, setCleanView] = useState(false);
  const [cleanBox, setCleanBox] = useState<[number, number, number, number] | null>(null);
  useEffect(() => {
    if (isRoofing || !cleanView || !sheet || gated) { setCleanBox(null); return; }
    let live = true;
    api<{ box: [number, number, number, number] }>(`/sheets/${sheet.id}/clean-box`)
      .then((r) => { if (live) { setCleanBox(r.box); setFitSignal((n) => n + 1); } })
      .catch(() => { if (live) setCleanBox(null); });
    return () => { live = false; };
  }, [isRoofing, cleanView, sheet?.id, gated]); // eslint-disable-line react-hooks/exhaustive-deps
  // Make the clean picture quietly a moment after the plan opens (kept on the server), so the button answers at once.
  useEffect(() => {
    if (isRoofing || !sheet || gated) return;
    const t = setTimeout(() => { api(`/sheets/${sheet.id}/clean-box`).catch(() => {}); }, 2500);
    return () => clearTimeout(t);
  }, [isRoofing, sheet?.id, gated]); // eslint-disable-line react-hooks/exhaustive-deps
  // A small popup with a turning circle shows from the click until the new picture is on screen.
  const [cleanBusy, setCleanBusy] = useState<string | null>(null);
  const imageUrl = useApiImage(
    sheet && !gated
      ? (isRoofing ? `/roofing/pages/${sheet.id}/image` : `/sheets/${sheet.id}/image${cleanView ? "?clean=true&v=2" : ""}`)
      : null,
    () => setImageFailed(true)
  );
  const fetchWorkflow = useCallback(async () => {
    if (isRoofing) return;
    setWorkflowLoadError("");
    try {
      setWorkflow(await api<WallWorkflow>(workflowPath));
    } catch (reason) {
      setWorkflowLoadError((reason as Error).message);
    }
  }, [isRoofing, workflowPath]);

  useEffect(() => { void fetchWorkflow(); }, [fetchWorkflow]);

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
  /** Scale, calibration and tag marking wait for the processing (and the plan) to be ready. */
  const locked = busy || processing || gated;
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
      const [fresh, cs] = isRoofing
        ? await Promise.all([
            api<RoofTakeoffItem[]>(`/roofing/pages/${sheetId}/items`).then((xs) => xs.map(roofItemToTakeoffItem)),
            api<RoofCondition[]>(`/roofing/projects/${projectId}/conditions`).then((xs) => xs.map(roofConditionToClassification)),
          ])
        : await Promise.all([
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
    } finally {
      syncing.current = false;
      lastSync.current = Date.now();
    }
  }, [sheetId, projectId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!loaded || !processing) return;
    const timer = window.setInterval(() => void syncSheet(), 5000);
    return () => window.clearInterval(timer);
  }, [loaded, processing, syncSheet]);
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
    if (isRoofing) {
      Promise.all([
        api<RoofPageDetail>(`/roofing/pages/${sheetId}`),
        api<RoofDocumentPage[]>(`/roofing/projects/${projectId}/pages`),
        api<RoofCondition[]>(`/roofing/projects/${projectId}/conditions`),
        api<RoofTakeoffItem[]>(`/roofing/pages/${sheetId}/items`),
      ])
        .then(([detail, allPages, conds, rItems]) => {
          if (!current) return;
          setRoofDetail(detail);
          setSheet(roofPageToSheet(detail.page));
          setSheets(allPages.map(roofPageToSheet));
          setClasses(conds.map(roofConditionToClassification));
          setItems(rItems.map(roofItemToTakeoffItem));
          void refreshRoofingIntelligence();
        })
        .catch((e) => { if (current) { setError(e.message); setSheetFailed(true); } });
      return () => { current = false; };
    }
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
      .catch((e) => { if (current) { setError(e.message); setSheetFailed(true); } });
    return () => { current = false; };
  }, [isRoofing, projectId, sheetId]);

  useEffect(() => setMarker(null), [selectedId]);

  // The markups of this plan.
  useEffect(() => {
    api<SheetMarkup[]>(isRoofing ? `/roofing/pages/${sheetId}/markups` : `/sheets/${sheetId}/markups`)
      .then((xs) => setMarkups(xs))
      .catch(() => { /* shown empty; Undo still works */ });
  }, [isRoofing, sheetId]);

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

  /** Walls whose two sides carry different boards and are not double traced yet: shown with a red mark. */
  const doubleFlags = useMemo(() => new Set((takeoff?.rows || []).flatMap((r) => r.runs.filter((x) => x.needs_double).map((x) => x.id))), [takeoff]);

  const active = classes.find((c) => c.id === activeId) || null;

  const chooseTool = useCallback((t: Tool) => {
    if (t === "calibrate" && (locked)) return;
    if (t !== "linear") pickedTag.current = null;
    setTool(t);
    if (t !== "select") setSelectedMarkupId(null);
    if (t !== "cutout") setSelectedId(null);
    if (t !== "select" && t !== "pan") setSelectedWallId(null);
    // Keep the active condition in step with the drawing tool.
    const kind = drawKind(t);
    if (kind && active?.kind !== kind) {
      setActiveId(classes.find((c) => c.kind === kind && c.name !== FLOOR_NAME)?.id || null);
    }
  }, [active, locked, classes]);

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
      if (e.key.toLowerCase() === "d" && canDouble) void doubleTrace(selectedId as string);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }); // eslint-disable-line react-hooks/exhaustive-deps

  const fetchTakeoff = useCallback(async () => {
    if (isRoofing) return;
    try {
      setTakeoff(await api<WallTakeoff>(`/sheets/${sheetId}/wall-takeoff`));
    } catch {
      /* the running totals are extra: the sheet still works without them */
    }
  }, [isRoofing, sheetId]);

  // The totals follow every change: a wall traced, removed or undone, a new height, a new scale.
  useEffect(() => {
    if (loaded) void fetchTakeoff(); // after the sheet and its items are in: one request on load
  }, [loaded, fetchTakeoff, items, sheet?.pixels_per_foot]);

  const fetchFloors = useCallback(async () => {
    try {
      if (isRoofing) {
        const list = await api<RoofSheetSummary[]>(`/roofing/projects/${projectId}/summary/by-sheet`);
        setFloors(roofSummaryToSheetSummaries(list));
      } else {
        setFloors((await api<{ sheets: SheetSummary[] }>(`/projects/${projectId}/summary/by-sheet`)).sheets);
      }
    } catch {
      setFloors((f) => f || []); // the tree still lists the plans
    }
  }, [isRoofing, projectId]);
  // After a change settles (an edit is on screen before the server has it).
  useEffect(() => {
    if (!loaded) return;
    const timer = window.setTimeout(() => void fetchFloors(), 700);
    return () => window.clearTimeout(timer);
  }, [loaded, fetchFloors, items, classes, sheet?.pixels_per_foot]);

  async function putColor(id: string, color: string) {
    const made = isRoofing
      ? roofConditionToClassification(await api<RoofCondition>(`/roofing/conditions/${id}`, { method: "PATCH", body: { color } }))
      : await api<Classification>(`/classifications/${id}`, { method: "PATCH", body: { color } });
    setClasses((cs) => cs.map((c) => (c.id === id ? made : c)));
    void fetchTakeoff();
  }
  /** A wall type's colour is one colour on every floor plan. */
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

  async function saveWallRun(tag: string, color: string, custom: { description: string } | undefined, height: WallHeight) {
    if (!pendingRun) return false;
    setError("");
    try {
      const reply = await api<WallRunReply>(`/sheets/${sheetId}/wall-runs`, {
        method: "POST", body: { tag, color, points: pendingRun, custom, height_ft: height.feet, height_label: height.label },
      });
      setItems((xs) => [...xs, reply.item]);
      setClasses((cs) => (cs.some((c) => c.id === reply.classification.id)
        ? cs.map((c) => (c.id === reply.classification.id ? reply.classification : c)) : [...cs, reply.classification]));
      recordCreate("wall run", [reply.item]);
      lastTag.current = tag;
      pickedTag.current = null;
      setPendingRun(null);
      // A wall type with no construction in the legend (or one the estimator added) asks what goes on it, right on the wall.
      const run = reply.takeoff.rows.flatMap((r) => r.runs).find((r) => r.id === reply.item.id);
      // The app reads the sides and materials from the legend itself. It asks only when a face's material is unknown.
      if (run?.needs_material) {
        asked.current = reply.item.id;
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

  /** The two directions of a double trace, shared by the menus and undo/redo. With `twinId` the same second trace
   * comes back (not a new one), so the other steps of the history still find it. */
  async function addSecondFace(id: string, twinId?: string) {
    const reply = await api<WallBuildReply & { twin: TakeoffItem }>(`/items/${id}/double-trace`,
      { method: "POST", body: twinId ? { twin_id: twinId } : undefined });
    setItems((xs) => byOrder([...xs.filter((x) => x.id !== reply.item.id && x.id !== reply.twin.id), reply.item, reply.twin]));
    return reply;
  }
  async function removeSecondFace(id: string) {
    const reply = await api<WallBuildReply & { removed: string | null }>(`/items/${id}/double-trace`, { method: "DELETE" });
    setItems((xs) => xs.filter((x) => x.id !== reply.removed).map((x) => (x.id === reply.item.id ? reply.item : x)));
    setSelectedId((sel) => (sel && sel === reply.removed ? reply.item.id : sel));
    return reply;
  }

  /** Right-click, "Double trace": the wall becomes two traces (face A and face B), each with its own materials. */
  async function doubleTrace(id: string) {
    setWallMenu(null);
    setError("");
    try {
      const reply = await addSecondFace(id);
      const first = reply.item.id, second = reply.twin.id;
      record({ label: "double trace", undo: async () => { await removeSecondFace(first); }, redo: async () => { await addSecondFace(first, second); } });
      setSelectedId(reply.item.id);
      // Each face takes its board from the legend by itself. The materials are only asked for when a side has none.
      const run = reply.takeoff.rows.flatMap((r) => r.runs).find((r) => r.id === reply.item.id);
      if (run?.needs_material) setBuildFor(reply.item.id);
      else if (run && !run.board_applies) say("Double traced. Neither side takes drywall board.");
      else say(`Both sides are set: ${["Side A", "Side B"].map((side) => {
        const d = run?.sides_detail.find((x) => x.side === side);
        return `${side.replace("Side ", "")}: ${d ? `${d.material || "board"} × ${d.layers}` : "no board"}`;
      }).join(" · ")}.`);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function singleTrace(id: string) {
    setWallMenu(null);
    setError("");
    try {
      const reply = await removeSecondFace(id);
      const first = reply.item.id, second = reply.removed;
      // With no second face left to bring back (it was deleted on its own) there is nothing to undo.
      if (second) record({ label: "back to one trace", undo: async () => { await addSecondFace(first, second); }, redo: async () => { await removeSecondFace(first); } });
      setSelectedId(reply.item.id);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  /** Right-click: make a traced wall one-sided (board on one face only) or two-sided (the same board on both faces). */
  async function setWallSides(id: string, mode: "one" | "two") {
    setWallMenu(null);
    setError("");
    const item = items.find((x) => x.id === id);
    const cls = item ? classes.find((c) => c.id === item.classification_id) : undefined;
    const run = takeoff?.rows.flatMap((r) => r.runs).find((r) => r.id === id);
    if (!item || !cls || !run) {
      setError("This wall is still being counted. Try again in a moment.");
      return;
    }
    const a = run.sides_detail.find((d) => d.side === "Side A") || run.sides_detail[0];
    const b = run.sides_detail.find((d) => d.side === "Side B");
    const material = a?.material || null;
    const layers = a?.layers || 1;
    const sides = mode === "one"
      ? [{ name: "Side A", material, layers }, { name: "Side B", material: null, layers: 0 }]
      : [{ name: "Side A", material, layers }, { name: "Side B", material: b?.material || material, layers: b?.layers || layers }];
    await saveBuild({ sides, include_framing: cls.include_framing, stud_spacing_in: cls.stud_spacing_in, scope: "run" }, id);
  }

  /** Save (or, with null, remove) the parts of a wall and refresh everything that counts them. */
  async function putHeights(id: string, parts: WallPart[] | null) {
    const reply = await api<WallBuildReply>(`/items/${id}/wall-heights`, parts ? { method: "PUT", body: { parts } } : { method: "DELETE" });
    setItems(await api<TakeoffItem[]>(`/sheets/${sheetId}/items`)); // a double-traced wall's second face changes too
    setClasses((cs) => cs.map((c) => (c.id === reply.classification.id ? reply.classification : c)));
    void fetchTakeoff();
  }

  /** The dialog's Save / Back to one height: a wall's parts are restored on undo and set again on redo. */
  async function saveHeights(id: string, parts: WallPart[] | null) {
    setError("");
    const before = ((items.find((x) => x.id === id)?.evidence as { parts?: WallPart[] } | null)?.parts || null);
    try {
      await putHeights(id, parts);
      record({ label: parts ? "split into heights" : "one height", undo: () => putHeights(id, before), redo: () => putHeights(id, parts) });
      setHeightsFor(null);
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    }
  }

  async function saveBuild(body: BuildSave, itemId?: string) {
    const id = itemId || buildItem?.id;
    if (!id) return false;
    setError("");
    try {
      const reply = await api<WallBuildReply>(`/items/${id}/wall-build`, { method: "PUT", body });
      setItems((xs) => xs.map((x) => (x.id === reply.item.id ? reply.item : x)));
      setClasses((cs) => cs.map((c) => (c.id === reply.classification.id ? reply.classification : c)));
      setBuildFor(null);
      void fetchTakeoff();
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    }
  }

  async function createItem(points: Point[]) {
    if (tool === "segment") {
      await createSegment(points);
      return;
    }
    if (!sheet) return;
    if (isRoofing) {
      const kind = drawKind(tool);
      const cond = (active && (!kind || active.kind === kind) ? active : null)
        || classes.find((c) => !kind || c.kind === kind)
        || classes[0];
      if (!cond) {
        setError("Create or select a Roofing condition first.");
        return;
      }
      try {
        const created = await api<RoofTakeoffItem>(`/roofing/pages/${sheet.id}/items`, {
          body: { condition_id: cond.id, points },
        });
        const adapted = roofItemToTakeoffItem(created);
        setItems((xs) => [...xs, adapted]);
        recordCreate("draw", [adapted]);
        void interpretRoofMarking(created.id, (kind || cond.kind) as Kind, tool, points, cond.id);
      } catch (e) {
        setError((e as Error).message);
      }
      return;
    }
    if (tool === "linear") {
      // A traced wall is always a legend wall type: the estimator names it (and its colour) right after tracing.
      if (!sheet.scale_verified || !sheet.pixels_per_foot) {
        setError("Verify this floor plan's scale first (Height panel, step 1).");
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
      await api(`${itemApi}/${id}`, { method: "DELETE" });
      record({ label: "delete", undo: () => restoreItems([id]), redo: () => removeItems([id]) });
    } catch (e) {
      setError((e as Error).message);
      const list = isRoofing
        ? (await api<RoofTakeoffItem[]>(`/roofing/pages/${sheetId}/items`)).map(roofItemToTakeoffItem)
        : await api<TakeoffItem[]>(`/sheets/${sheetId}/items`);
      setItems(list);
    }
  }

  async function updateScale(values: Partial<Pick<Sheet, "pixels_per_foot" | "scale_text" | "scale_source">> & { default_pitch?: string } = {}) {
    setBusy(true);
    setError("");
    try {
      if (isRoofing) {
        const updatedPage = await api<RoofDocumentPage>(`/roofing/pages/${sheetId}`, {
          method: "PATCH",
          body: { ...values, scale_verified: true },
        });
        setSheet(roofPageToSheet(updatedPage));
        setItems((await api<RoofTakeoffItem[]>(`/roofing/pages/${sheetId}/items`)).map(roofItemToTakeoffItem));
        setRoofDetail(await api<RoofPageDetail>(`/roofing/pages/${sheetId}`));
        return true;
      }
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

  async function runRoofDetect() {
    setBusy(true);
    setError("");
    try {
      const det = await api<{ status: string; source: string; detections_count: number }>(`/roofing/pages/${sheetId}/detect`, { method: "POST" });
      setRoofDetail(await api<RoofPageDetail>(`/roofing/pages/${sheetId}`));
      await refreshRoofingIntelligence();
      say(`Roofing detection (${det.source}): ${det.detections_count} entities found.`);
    } catch (e) {
      setError((e as Error).message);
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
      t.q += it.quantity || 0;
      t.n += 1;
      m.set(it.classification_id, t);
    }
    return m;
  }, [items]);

  const idx = sheets.findIndex((s) => s.id === sheetId);
  const presetValue = sheet && sheet.scale_source !== "calibrated"
    ? SCALE_PRESETS.find((p) => sheet.pixels_per_foot && Math.abs(p.inchesPerFoot * sheet.dpi - sheet.pixels_per_foot) < 0.01)?.label || ""
    : "";

  const sel = items.find((it) => it.id === selectedId) || null;
  // The wall whose materials are open: only one the app needs an answer for (or one the estimator asked to change). A wall the
  // app could read (the same board on both faces, or one face) is counted at once, with no question.
  const buildId = buildFor || "";
  // The selected wall can be double traced: a traced legend wall that is not already two traces.
  const selectedWall = items.find((it) => it.id === selectedId && it.kind === "linear");
  const canDouble = !!(selectedWall && (selectedWall.evidence as { kind?: string; face?: string } | null)?.kind === "wall_run"
    && !(selectedWall.evidence as { face?: string } | null)?.face);
  const buildItem = !pendingRun ? items.find((it) => it.id === buildId && it.kind === "linear") : undefined;
  const buildCond = buildItem ? classes.find((c) => c.id === buildItem.classification_id) : undefined;
  const buildEvidence = buildItem?.evidence as { parts?: WallPart[]; height_ft?: number } | null | undefined;
  const buildHeight = buildEvidence?.parts?.length
    ? buildEvidence.parts.reduce((sum, part) => sum + part.share * part.height_ft, 0)
    : buildEvidence?.height_ft ?? sheet?.wall_height_ft ?? null;
  const showBuild = !!(buildItem && buildCond?.tag);
  // The counted materials of the selected wall, shown read-only (right-click, Show materials, or the panel).
  const shownRow = showFor && selectedId === showFor && !showBuild
    ? takeoff?.rows.find((r) => r.runs.some((run) => run.id === showFor || run.twin_id === showFor)) : undefined;
  const shownRun = shownRow?.runs.find((run) => run.id === showFor || run.twin_id === showFor);
  const canShowWalls = isRoofing ? !!roofDetail : !!(workflow?.scale_verified && workflow.red_ready);
  const overlays = useMemo<WallOverlay[]>(() => {
    if (isRoofing) return roofDetailToOverlays(roofDetail, showMarks);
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
  }, [isRoofing, roofDetail, showMarks, workflow]);

  // Draw more of a wall type or area, from the tree or the assemblies list.
  const drawMore = (c: Classification) => {
    showTypes([c.id], true);
    if (isRoofing || c.kind !== "linear") chooseClass(c);
    else if (c.name === SEGMENT_NAME) chooseTool("segment");
    else { pickedTag.current = c.tag || null; chooseTool("linear"); }
  };
  const traceTag = (tag: string) => {
    pickedTag.current = tag;
    chooseTool("linear");
    say(`Trace the ${tag} wall: click corner to corner, double-click to finish.`);
  };

  /** Rooms found from the drawing's walls, added as floor areas once the estimator says yes. */
  async function findRooms() {
    if (!sheet || finding) return;
    if (!sheet.pixels_per_foot) { setError("Set this plan's scale first, then look for rooms."); return; }
    setFinding(true);
    say("Looking for rooms on this plan…");
    try {
      const run = await api<{ id: string; error: string | null; result: { rooms?: { points: Point[]; area_sqft?: number }[] } | null }>(
        `/sheets/${sheet.id}/detect-rooms`, { body: {} });
      const found = run.result?.rooms || [];
      if (!found.length) { setNotice(""); setError(run.error || "No closed rooms were found on this plan."); return; }
      setRooms({ runId: run.id, found });
      setNotice("");
    } catch (e) {
      setNotice("");
      setError((e as Error).message);
    } finally {
      setFinding(false);
    }
  }
  async function addRooms() {
    if (!rooms) return;
    try {
      let floor = classes.find((c) => c.kind === "area" && c.name === FLOOR_NAME);
      if (!floor) {
        floor = await api<Classification>(`/projects/${projectId}/classifications`, {
          body: { name: FLOOR_NAME, kind: "area", color: "#38bdf8", layers: 0, include_framing: false },
        });
        setClasses((cs) => [...cs, floor!]);
      }
      const into = floor.id;
      const made = await api<TakeoffItem[]>(`/ai/runs/${rooms.runId}/apply-rooms`, {
        body: { rooms: rooms.found.map((r, index) => ({ index, points: r.points, classification_id: into })) },
      });
      setItems((xs) => [...xs, ...made]);
      recordCreate("rooms", made);
      setRooms(null);
      say(`${made.length} ${made.length === 1 ? "room" : "rooms"} added as floor areas. Undo takes them away.`);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  const toolAction = (id: string, label: string, key: string, icon: RibbonAction["icon"], t: Tool, hint: string, disabled?: boolean): RibbonAction =>
    ({ id, label, key, icon, hint, disabled, on: tool === t, run: () => chooseTool(t) });
  const doubleAction: RibbonAction = { id: "double-trace", label: "Double trace", key: "D", icon: "double", disabled: !canDouble,
    run: () => { if (selectedId) void doubleTrace(selectedId); }, hint: "Make the selected wall two traces, one per face" };
  const straightAction: RibbonAction = { id: "straight", label: "Straight", key: "O", icon: "ortho", on: ortho, run: () => setOrtho((v) => !v),
    hint: "Every new line is drawn straight (horizontal or vertical)" };
  const reportActions: RibbonAction[] = [
    { id: "r-excel", label: "Takeoff Excel", icon: "excel", run: () => void download(isRoofing ? `/roofing/projects/${projectId}/export.xlsx` : `/projects/${projectId}/export.xlsx`, isRoofing ? "roofing-takeoff.xlsx" : "takeoff.xlsx"), hint: "Download the takeoff as an Excel file" },
    { id: "r-csv", label: "Takeoff CSV", icon: "list", run: () => void download(isRoofing ? `/roofing/projects/${projectId}/export.csv` : `/projects/${projectId}/export.csv`, isRoofing ? "roofing-takeoff.csv" : "takeoff.csv"), hint: "Download as CSV for estimating software" },
    ...(!isRoofing ? [{ id: "r-pdf", label: "Plans PDF", icon: "pdf" as const, run: () => void download(`/projects/${projectId}/export.pdf`, "annotated-plans.pdf"), hint: "Download the plans with their marks as a PDF" }] : []),
    { id: "print", label: "Print", icon: "print", run: () => window.print(), hint: "Print this plan (your browser's print dialog)" },
    { id: "email", label: "Email job", icon: "mail", run: emailJob, hint: "Open an email with the counted quantities. Nothing is sent or attached." },
  ];

  const wallTypes = classes.filter((c) => c.kind === "linear" && c.name !== SEGMENT_NAME);
  const buildText = (c: Classification) => {
    const sides = (c.build || c.legend_build)?.sides.filter((x) => x.layers);
    return sides?.length ? sides.map((x) => `${x.layers} × ${x.material || "board"}`).join("  |  ") : "No materials chosen yet";
  };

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
        { id: "m-rescan", label: isRoofing ? "Detect roofing elements (Jev)" : "Find wall tags again", icon: "search", disabled: isRoofing ? locked : (locked || !sheet?.scale_verified),
          run: () => (isRoofing ? void runRoofDetect() : void runWallAction(`${workflowPath}/rescan`)), hint: isRoofing ? "Detect roof planes, drains, slopes, and assemblies with Jev" : "Search this plan for its printed wall tags again" },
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
        { id: "v-marks", label: isRoofing ? "Roof detections" : "Wall marks", icon: "eye", on: showMarks, run: () => setShowMarks((v) => !v), hint: isRoofing ? "Show or hide detected roofing overlays" : "Show or hide the wall marks" },
      ] },
      { name: "Markup", actions: [
        { id: "mark-color", label: `Colour: ${MARK_COLORS[markIdx].name}`, icon: "paint", run: () => setMarkIdx((i) => (i + 1) % MARK_COLORS.length), hint: "Markup colour: click to change it to the next colour" },
        toolAction("markup-pen", "Pen", "U", "pen", "pen", "Draw a line on the plan. Double-click to finish."),
        toolAction("highlighter", "Highlighter", "Y", "highlight", "highlight", "Highlight a rectangle of the plan: click two opposite corners"),
        toolAction("note", "Note", "N", "chat", "note", "Put a note on the plan: click where it goes, then type it"),
        { id: "image", label: "Image", icon: "picture", run: () => imageInput.current?.click(), hint: "Put a picture from this computer on the plan (up to 2 MB)" },
      ] },
    ] },
    { name: isRoofing ? "Roofing" : "Assemblies", groups: [
      { name: "Takeoff", actions: [
        toolAction("linear", isRoofing ? "Ridge / Valley" : "Wall", "L", "wall", "linear", isRoofing ? "Trace a ridge, hip, valley, or flashing line; double-click to finish." : "Trace a wall corner to corner; double-click to finish. The wall type is asked for next."),
        toolAction("rectangle", isRoofing ? "Roof Plane" : "Rectangle", "R", "rect", "rect", isRoofing ? "Two opposite corners measure a rectangular roof area" : "Two opposite corners measure a rectangular area"),
        toolAction("area", isRoofing ? "Roof Polygon" : "Area", "A", "area", "area", isRoofing ? "Click roof field corners; double-click to close and compute Squares" : "Click the corners of an area; double-click to close"),
        toolAction("single-click", isRoofing ? "One-Click Roof" : "Fill floor", "F", "fill", "fill", isRoofing ? "Click inside a closed roof boundary to measure roof area" : "Click inside a closed room to measure its floor"),
        toolAction("count", isRoofing ? "Penetration" : "Count", "C", "count", "count", isRoofing ? "Click each drain, skylight, or penetration to count it" : "Click each item to count it"),
        ...(!isRoofing ? [{ id: "rooms", label: "Find rooms", icon: "search" as const, disabled: locked || finding, run: () => void findRooms(), hint: "Find the closed rooms of this plan and add them as floor areas" }] : []),
        { id: "new-section", label: isRoofing ? "New roof condition" : "New section", icon: "plus", run: () => setAsk({ kind: "section" }), hint: isRoofing ? "Start a new roofing area condition" : "Start a new area condition with its own name" },
      ] },
      ...(!isRoofing ? [{ name: "Walls", actions: [
        doubleAction,
        { id: "e-materials", label: "Materials", icon: "layers" as const, disabled: !selectedWall,
          run: () => { if (selectedId) { setTool("select"); setShowFor(selectedId); setBuildFor(null); } }, hint: "Show what the selected wall is counted with" },
        { id: "e-change", label: "Change materials", icon: "calc" as const, disabled: !selectedWall,
          run: () => { if (selectedId) { setShowFor(null); setBuildFor(selectedId); } }, hint: "Change what goes on each side of the selected wall" },
        { id: "e-height", label: "Split into heights", icon: "resize" as const, disabled: !selectedWall,
          run: () => { if (selectedId) { setTool("select"); setHeightsFor(selectedId); setShowFor(null); setBuildFor(null); } }, hint: "Give parts of the selected wall their own heights" },
      ] }] : []),
      { name: "Edit", actions: [
        { id: "undo", label: "Undo", key: "Ctrl+Z", icon: "undo", disabled: !undoStack.current.length, run: () => step("undo"), hint: "Undo the last change" },
        { id: "redo", label: "Redo", key: "Ctrl+Shift+Z", icon: "redo", disabled: !redoStack.current.length, run: () => step("redo"), hint: "Redo the change you undid" },
        straightAction,
        toolAction("select", "Select", "V", "select", "select", "Click a wall or area to select it. Drag its corners to resize or reshape."),
        toolAction("cutout", "Cutout", "X", "cutout", "cutout", "Cut a hole (shaft, column) out of the selected area"),
        { id: "copy", label: "Copy", key: "Ctrl+C", icon: "copy", disabled: !selectedId, run: copySelected, hint: "Copy the selected wall or area" },
        { id: "paste", label: "Paste", key: "Ctrl+V", icon: "paste", disabled: !clipboard, run: () => void pasteItem(), hint: "Paste the copied item a little way off" },
        { id: "duplicate", label: "Duplicate", key: "Ctrl+D", icon: "copy", disabled: !selectedId, run: () => selectedId && void pasteItem(selectedId), hint: "Make a copy of the selected item next to it" },
        { id: "delete", label: "Delete", key: "Del", icon: "trash", disabled: !selectedId && !selectedMarkupId, run: deleteSelected, hint: "Delete the selected wall, area or markup (Undo brings it back)" },
      ] },
      { name: "Size", actions: [
        { id: "resize-to", label: "Resize", icon: "resize", disabled: !selectedId, run: resizeTo, hint: "Resize the selected wall or area to a percent" },
        { id: "bigger", label: "Bigger", key: "]", icon: "plus", disabled: !selectedId, run: () => void resizeSelected(1.1), hint: "Make the selected item 10% bigger" },
        { id: "smaller", label: "Smaller", key: "[", icon: "minus", disabled: !selectedId, run: () => void resizeSelected(1 / 1.1), hint: "Make the selected item 10% smaller" },
      ] },
    ], extra: (
      <div className="mb-asm">
        <span className="mb-name">{isRoofing ? "Roofing conditions" : "Wall assemblies"} · {wallTypes.length}</span>
        {wallTypes.length === 0 && <p>{isRoofing ? "No linear roofing conditions yet." : "No wall types yet. They are read from the legend, or added when you trace a wall."}</p>}
        <ul>
          {wallTypes.map((c) => (
            <li key={c.id}>
              <button type="button" onClick={() => drawMore(c)} title={`Trace ${c.tag || c.name}`}>
                <i style={{ background: c.color }} /><b>{c.tag || c.name}</b><span>{isRoofing ? (c.notes || "Roofing linear condition") : buildText(c)}</span>
              </button>
            </li>
          ))}
        </ul>
        <button type="button" className="mb-link" onClick={() => router.push(`/projects/${projectId}?tab=conditions`)}>
          {isRoofing ? "Edit roofing conditions" : "Edit wall types and conditions"}
        </button>
      </div>
    ) },
    { name: "Takeoff", current: true, hint: "You are on the takeoff (this plan)", run: () => undefined },
    { name: "Estimate", disabled: true, hint: "Cost estimating is not part of this app yet" },
    { name: "Quantities", on: listOpen, hint: "Show or hide the quantity list under the plan", run: () => setListOpen((v) => !v) },
    { name: "BOQ", hint: "The project's bill of quantities and its exports", run: () => router.push(`/projects/${projectId}?tab=summary`) },
    { name: "Reports", plain: true, hint: "Download the takeoff, print or email it", groups: [{ name: "Reports", actions: reportActions }] },
    { name: "Analytics", hint: "All projects with their numbers", run: () => router.push("/projects") },
  ];
  const hiddenTags = new Set(classes.filter((c) => hidden.has(c.id) && c.tag).map((c) => c.tag));
  const openPlan = (id: string) => {
    const s = sheets.find((x) => x.id === id);
    if (s) addTab(projectId, { sheetId: id, label: `${s.number} ${s.title || ""}`.trim() });
    router.push(`/projects/${projectId}/sheets/${id}`);
  };
  const overlaySheet = sheets.find((s) => s.id === overlayId && s.id !== sheetId) || null;
  const overlayUrl = useApiImage(overlaySheet ? (isRoofing ? `/roofing/pages/${overlaySheet.id}/image` : `/sheets/${overlaySheet.id}/image`) : null);

  /** The floor-plan tree of the right panel. "floors": the plans with their traced walls, materials and floor total. "legend": the wall types still to trace. */
  const renderTree = (part: "floors" | "legend") => sheet && !isRoofing ? (
    <SplitHeightsContext.Provider value={(id) => { setTool("select"); setSelectedId(id); setShowFor(null); setBuildFor(null); setHeightsFor(id); }}>
      <TakeoffTree part={part} sheets={sheets} floors={floors} classes={classes} currentId={sheetId} takeoff={takeoff} items={items}
                  scaleVerified={sheet!.scale_verified && !!sheet!.pixels_per_foot} hidden={hidden} onShow={showTypes}
                  onColor={(id, color) => void setTypeColor(id, color)} onDraw={drawMore} onTraceTag={traceTag}
                  onRescan={() => void runWallAction(`${workflowPath}/rescan`)} rescanning={busy || processing} onOpenPlan={openPlan}
                  open={folders} onToggle={(key, value) => setFolders((f) => ({ ...f, [key]: value }))}
                  selectedId={selectedId} onRemoveRun={(id) => void deleteItem(id)}
                  onSelectRun={(id) => { setTool("select"); setSelectedId(id); setShowFor(null); }}
                  onShowMaterials={(id) => { setTool("select"); setSelectedId(id); setBuildFor(null); setShowFor(id); }} />
    </SplitHeightsContext.Provider>
  ) : null;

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
      <ProcessingPopup projectId={projectId} trade={trade} modal onDone={setPlanReady}>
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

      <ToolsBar trade={trade} tool={tool} onChoose={chooseTool} locked={locked}
        ortho={ortho} onOrtho={() => setOrtho((v) => !v)}
        snapPoints={snapPoints} onSnapPoints={() => setSnapPoints((v) => !v)}
        grid={showGrid} onGrid={() => setShowGrid((v) => !v)}
        snapGrid={snapGrid} onSnapGrid={() => setSnapGrid((v) => !v)}
        onAutoCount={() => (isRoofing ? void runRoofDetect() : void runWallAction(`${workflowPath}/rescan`))}
        autoCountDisabled={isRoofing ? locked : (locked || !sheet?.scale_verified)}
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
            placeholder="Ceiling soffit" examples={["Ceiling soffit", "Shaft wall lining"]} submitLabel="Create section"
            onCancel={() => setAsk(null)}
            onSubmit={(value) => {
              if (!value.trim()) return "Type a name for the section.";
              setAsk(null);
              void createSection(value.trim());
              return null;
            }} />
        )}
        {ask?.kind === "resize" && (
          <ValuePrompt title="Resize the selected wall or area" message="What percent of its current size should it be? 120 is 20% bigger, 80 is 20% smaller."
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
        <LeftPanel trade={trade} open={leftOpen} onOpen={setLeftOpen} tab={leftTab} onTab={setLeftTab}
          sheets={sheets} currentId={sheetId} onOpenPlan={openPlan} classes={classes} items={items}
          hidden={hidden} onShow={showTypes} locks={locks}
          onLock={(id, lock) => setLocks((l) => { const n = new Set(l); if (lock) n.add(id); else n.delete(id); return n; })}
          selectedId={selectedId}
          onSelectItem={(id) => { setTool("select"); setSelectedId(id); setSelectedMarkupId(null); setSelectedWallId(null); setRightTab("walls"); setShowSide(true); }}
          onHome={() => router.push("/home")} onGallery={() => setGalleryOpen(true)} seed={leftSeed} />
        {galleryOpen && (
          <PlanGallery trade={trade} sheets={sheets} currentId={sheetId} projectId={projectId} onClose={() => setGalleryOpen(false)} />
        )}
        {sheet && planReady ? (
          <Viewer
            imageUrl={imageUrl} fitBox={cleanView ? cleanBox : null}
            imageFailed={imageFailed}
            width={sheet.width}
            height={sheet.height}
            ppf={sheet.pixels_per_foot}
            items={items.filter((x) => !hidden.has(x.classification_id))}
            doubleFlags={doubleFlags}
            classifications={classes}
            active={active}
            tool={tool}
            selectedId={selectedId}
            onSelect={(id) => { if (id && locks.has(items.find((x) => x.id === id)?.classification_id || "")) return; setSelectedId(id); setSelectedMarkupId(null); if (id) setSelectedWallId(null); }}
            onCreate={createItem}
            onDelete={deleteItem}
            onCalibrate={calibrate}
            fitSignal={fitSignal}
            ortho={ortho}
            snapPoints={snapPoints}
            grid={showGrid}
            snapGrid={snapGrid}
            wallOverlays={overlays.filter((o) => !o.tag || !hiddenTags.has(o.tag))}
            onWallMenu={(id, x, y, at) => {
              // The menu works on this wall, so it becomes the selection, without the popup a left click opens.
              if (id !== selectedId) { setSelectedId(id); }
              setSelectedMarkupId(null);
              setSelectedWallId(null);
              setStageMenu(null);
              setWallMenu({ id, x, y, at });
            }}
            onStageMenu={(x, y, at) => { setWallMenu(null); setStageMenu({ x, y, at }); }}
            onFloor={createFloor}
            onNotice={setError}
            fillAt={fillAt}
            zoomSignal={zoomSignal}
            onCursor={setCursorAt}
            onZoom={setZoomScale}
            sideLines={showBuild && buildItem && !(buildItem.evidence as { face?: string } | null)?.face ? { itemId: buildItem.id, active: buildSide, onPick: setBuildSide } : null}
            showDetections={canShowWalls && showDetections && showMarks}
            showAnnotations={canShowWalls && showAnnotations && showMarks}
            selectedWallId={selectedWallId}
            selectWall={selectWall}
            marker={marker}
            onUpdate={updateItem}
            onCutout={cutout}
            markups={markups}
            selectedMarkupId={selectedMarkupId}
            onMarkupSelect={(id) => { setSelectedMarkupId(id); setSelectedId(null); setSelectedWallId(null); }}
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

        {pendingRun && sheet && takeoff && (
          <TagPicker palette={takeoff.palette} tags={takeoff.tags}
            points={pendingRun}
            lengthFt={sheet.pixels_per_foot ? polylineLength(pendingRun) / sheet.pixels_per_foot : null}
            sheetId={sheetId} onSave={saveWallRun} onCancel={() => setPendingRun(null)}
            suggested={pickedTag.current ? { tag: pickedTag.current, why: "the wall type you picked in the list" }
              : suggestTag(pendingRun, overlays, takeoff.tags.map((t) => t.tag), sheet.pixels_per_foot, lastTag.current)} />
        )}

        {showBuild && buildItem && buildCond && (
          // A double trace (or its undo) changes which sides the form is for, so it starts again.
          <WallBuildPopup key={`${buildItem.id}:${(buildItem.evidence as { face?: string } | null)?.face || ""}`} item={buildItem} condition={buildCond}
            lengthFt={buildItem.quantity} heightFt={buildHeight}
            activeSide={buildSide} onActiveSide={setBuildSide} onSave={saveBuild} auto={asked.current === buildItem.id}
            onClose={() => { setBuildFor(null); }} />
        )}

        {shownRow && shownRun && (
          <MaterialsPopup tag={shownRow.tag} color={shownRow.color} run={shownRun}
            onClose={() => setShowFor(null)}
            onEdit={() => { setShowFor(null); setBuildFor(shownRun.id); }} />
        )}

        {heightsFor && sheet && (() => {
          const item = items.find((x) => x.id === heightsFor);
          const cls = item ? classes.find((c) => c.id === item.classification_id) : undefined;
          const ev = (item?.evidence || {}) as { parts?: WallPart[]; height_ft?: number; height_label?: string };
          if (!item || !cls) return null;
          const current = ev.parts?.length === 1
            ? { feet: ev.parts[0].height_ft, label: ev.parts[0].height_label }
            : ev.height_ft ? { feet: ev.height_ft, label: ev.height_label || "" } : null;
          return (
            <WallHeightsPopup key={item.id} sheetId={sheetId} tag={cls.tag || cls.name} color={cls.color} lengthFt={item.quantity || 0}
              points={item.points}
              parts={ev.parts || []} current={current}
              onSave={(parts) => saveHeights(item.id, parts)} onClear={() => saveHeights(item.id, null)} onCancel={() => setHeightsFor(null)} />
          );
        })()}

        {wallMenu && (() => {
          const target = items.find((x) => x.id === wallMenu.id);
          const isWall = target?.kind === "linear" && (target.evidence as { kind?: string } | null)?.kind === "wall_run";
          const doubled = !!(target?.evidence as { face?: string } | null)?.face;
          const id = wallMenu.id;
          const entries: MenuEntry[] = [
            ...(isWall ? [
              { label: "Show materials", icon: "layers" as const, onClick: () => { setShowFor(id); setBuildFor(null); } },
              { label: "Change materials…", icon: "resize" as const, onClick: () => { setShowFor(null); setBuildFor(id); } },
              { label: "Split into heights…", icon: "resize" as const, onClick: () => { setHeightsFor(id); setShowFor(null); setBuildFor(null); } },
              doubled
                ? { label: "Back to one trace", icon: "wall" as const, onClick: () => void singleTrace(id) }
                : { label: "Double trace (two sides)", icon: "wall" as const, onClick: () => void doubleTrace(id) },
              ...(!doubled ? [(() => {
                const run = takeoff?.rows.flatMap((r) => r.runs).find((r) => r.id === id);
                const oneSided = !!run && run.sides_detail.length === 1;
                return oneSided
                  ? { label: "Make it two-sided (board on both sides)", icon: "wall" as const, onClick: () => void setWallSides(id, "two") }
                  : { label: "Make it one-sided (board on one side only)", icon: "wall" as const, onClick: () => void setWallSides(id, "one") };
              })()] : []),
              { divider: true as const },
            ] : []),
            { label: "Copy", icon: "copy" as const, shortcut: "Ctrl+C", onClick: copySelected },
            { label: "Duplicate", icon: "paste" as const, shortcut: "Ctrl+D", onClick: () => void pasteItem(id) },
            { divider: true as const },
            { label: "Bigger 10%", icon: "plus" as const, shortcut: "]", onClick: () => void resizeSelected(1.1) },
            { label: "Smaller 10%", icon: "minus" as const, shortcut: "[", onClick: () => void resizeSelected(1 / 1.1) },
            { label: "Resize to…", icon: "resize" as const, onClick: resizeTo },
            { divider: true as const },
            { label: "Fill floor here", icon: "fill" as const, shortcut: "F", hint: "Fill and measure the room this wall is in", onClick: () => setFillAt({ n: Date.now(), at: wallMenu.at, near: true }) },
            { divider: true as const },
            { label: "Delete", icon: "trash" as const, shortcut: "Del", danger: true, onClick: () => void deleteItem(id) },
          ];
          return <ContextMenu x={wallMenu.x} y={wallMenu.y} entries={entries} onClose={() => setWallMenu(null)} />;
        })()}

        {stageMenu && (
          <ContextMenu x={stageMenu.x} y={stageMenu.y} onClose={() => setStageMenu(null)} entries={[
            { label: "Fill floor here", icon: "fill", shortcut: "F", hint: "Fill and measure the room around this point", onClick: () => setFillAt({ n: Date.now(), at: stageMenu.at, near: true }) },
            { divider: true },
            { label: "Trace a wall", icon: "wall", shortcut: "L", onClick: () => chooseTool("linear") },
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

        {(() => {
          const mark = workflow?.walls.find((w) => w.id === selectedWallId);
          if (!mark || !workflow) return null;
          const path = `/sheets/${sheetId}/walls/${mark.id}/review`;
          const tag = mark.review_tag || mark.tag || "";
          const waiting = busy || processing;
          return (
            <div className="mark-card" role="dialog" aria-label="Wall tag on the plan">
              <div className="mark-head">
                <b>Wall tag {tag || "(no type)"}</b>
                <span>{mark.review_status === "pending" ? (mark.requires_review ? "Please check" : "Found") : mark.review_status}</span>
                <button type="button" onClick={() => setSelectedWallId(null)} aria-label="Close"><Icon name="close" size={13} /></button>
              </div>
              {mark.wall_type?.description && <p>{mark.review_type?.description || mark.wall_type.description}</p>}
              {mark.verification?.issues.map((issue) => <p key={issue} className="mark-issue">{issue}</p>)}
              <label>Wall type
                <select value={tag} disabled={waiting} onChange={(e) => void runWallAction(path, { action: "change_type", tag: e.target.value })}>
                  {!tag && <option value="">Choose…</option>}
                  {workflow.wall_types.map((t) => <option key={t.tag} value={t.tag}>{t.tag}</option>)}
                </select>
              </label>
              <div className="mark-row">
                <button type="button" className="primary" disabled={waiting || mark.review_status === "kept"} onClick={() => void runWallAction(path, { action: "keep" })}>Keep</button>
                <button type="button" disabled={waiting || mark.review_status === "removed"} onClick={() => void runWallAction(path, { action: "remove" })}>Remove</button>
                <button type="button" disabled={waiting || !mark.annotation} title={mark.annotation ? "Ask the AI to check this wall again" : "This mark has not been checked by the AI yet"}
                  onClick={() => void runWallAction(path, { action: "reverify" })}>Check again</button>
              </div>
            </div>
          );
        })()}

        {rooms && (
          <div className="mark-card" role="dialog" aria-label="Rooms found">
            <div className="mark-head"><b>{rooms.found.length} {rooms.found.length === 1 ? "room" : "rooms"} found</b>
              <button type="button" onClick={() => setRooms(null)} aria-label="Close"><Icon name="close" size={13} /></button>
            </div>
            <p>{Math.round(rooms.found.reduce((sum, r) => sum + (r.area_sqft || 0), 0)).toLocaleString()} sq ft in all. Add them as floor areas? Check them on the plan afterwards.</p>
            <div className="mark-row">
              <button type="button" className="primary" onClick={() => void addRooms()}>Add them</button>
              <button type="button" onClick={() => setRooms(null)}>No</button>
            </div>
          </div>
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
        <RightPanel trade={trade} open={showSide} tab={rightTab} onTab={setRightTab} sheet={sheet} workflow={workflow} locked={locked}
          items={items} classes={classes} hidden={hidden} onShow={showTypes} selectedId={selectedId}
          onRescan={() => (isRoofing ? void runRoofDetect() : void runWallAction(`${workflowPath}/rescan`))} onFindRooms={() => void findRooms()}
          onVerifyScale={() => updateScale()}
          onPresetScale={(label) => {
            const p = SCALE_PRESETS.find((x) => x.label === label);
            if (p && sheet) void updateScale({ pixels_per_foot: sheet.dpi * p.inchesPerFoot, scale_text: p.label, scale_source: "preset" });
          }}
          onCalibrate={() => chooseTool("calibrate")}
          onMaterials={(id) => { setTool("select"); setSelectedId(id); setBuildFor(null); setShowFor(id); }}
          onHeights={(id) => { setTool("select"); setSelectedId(id); setShowFor(null); setBuildFor(null); setHeightsFor(id); }}
          onDouble={(id) => void doubleTrace(id)} onDelete={(id) => void deleteItem(id)}
          roofDetail={roofDetail}
          onUpdateRoofClass={isRoofing ? async (patch) => {
            await api(`/roofing/pages/${sheetId}/classification`, { method: "PATCH", body: patch });
            const nextDetail = await api<RoofPageDetail>(`/roofing/pages/${sheetId}`);
            setRoofDetail(nextDetail);
            setSheet(roofPageToSheet(nextDetail.page));
          } : undefined}
          onRetryRoofOcr={isRoofing ? async () => {
            await api(`/roofing/pages/${sheetId}/ocr/retry`, { method: "POST" });
            say("OCR retry queued for this Roofing sheet.");
          } : undefined}
          onUpdatePagePitch={isRoofing ? async (pitch) => {
            await api(`/roofing/pages/${sheetId}`, { method: "PATCH", body: { default_pitch: pitch } });
            const [nextDetail, rItems] = await Promise.all([
              api<RoofPageDetail>(`/roofing/pages/${sheetId}`),
              api<RoofTakeoffItem[]>(`/roofing/pages/${sheetId}/items`),
            ]);
            setRoofDetail(nextDetail);
            setSheet(roofPageToSheet(nextDetail.page));
            setItems(rItems.map(roofItemToTakeoffItem));
          } : undefined}
          onUpdateItemPitch={isRoofing ? async (itemId, pitch) => {
            await patchItem(itemId, { pitch });
          } : undefined}
          onApproveRoofItem={isRoofing ? async (itemId) => {
            try {
              const saved = await api<RoofTakeoffItem>(`/roofing/items/${itemId}/approve`, { method: "POST" });
              setItems((cur) => cur.map((x) => (x.id === itemId ? roofItemToTakeoffItem(saved) : x)));
            } catch (e) {
              setError(e instanceof Error ? e.message : "Could not approve item.");
            }
          } : undefined}
          onUnlockRoofItem={isRoofing ? async (itemId) => {
            try {
              const saved = await api<RoofTakeoffItem>(`/roofing/items/${itemId}/unlock`, { method: "POST" });
              setItems((cur) => cur.map((x) => (x.id === itemId ? roofItemToTakeoffItem(saved) : x)));
            } catch (e) {
              setError(e instanceof Error ? e.message : "Could not unlock item.");
            }
          } : undefined}
          onOpenRoofPage={isRoofing ? openPlan : undefined}
          activeClassId={activeId}
          onSelectClass={(id) => { const c = classes.find((x) => x.id === id); if (c) chooseClass(c); }}
          roofLevels={isRoofing ? roofLevels : undefined}
          roofAssemblies={isRoofing ? roofAssemblies : undefined}
          roofCalcs={isRoofing ? roofCalcs : undefined}
          roofIssues={isRoofing ? roofIssues : undefined}
          roofAiStatus={isRoofing ? roofAiStatus : undefined}
          roofSuggestion={isRoofing ? roofSuggestion : undefined}
          onApplyRoofSuggestion={isRoofing ? async (s) => {
            if (!s.item_id) { setRoofSuggestion(null); return; }
            await patchItem(s.item_id, {
              ...(s.suggested_condition_id ? { classification_id: s.suggested_condition_id } : {}),
              ...(s.suggested_assembly_id ? { assembly_id: s.suggested_assembly_id } : {}),
              ...(s.edge_role ? { edge_role: s.edge_role } : {}),
              ...(s.scope === "demo" || s.scope === "new" ? { scope: s.scope } : {}),
              ...(s.suggested_pitch ? { pitch: s.suggested_pitch } : {}),
              ...(s.suggested_parapet_height_ft != null ? { parapet_height_ft: s.suggested_parapet_height_ft } : {}),
            });
            setRoofSuggestion(null);
            say(`Applied suggested classification: ${s.component}`);
          } : undefined}
          onDismissRoofSuggestion={isRoofing ? () => setRoofSuggestion(null) : undefined}
          onPatchRoofItem={isRoofing ? async (itemId, patch) => {
            await patchItem(itemId, patch);
          } : undefined}
          onRejectRoofItem={isRoofing ? async (itemId, reason) => {
            const saved = await api<RoofTakeoffItem>(`/roofing/items/${itemId}/reject`, { method: "POST", body: { reason } });
            setItems((cur) => cur.map((x) => (x.id === itemId ? roofItemToTakeoffItem(saved) : x)));
            void refreshRoofingIntelligence();
          } : undefined}
          onRecalculateRoof={isRoofing ? async () => {
            const res = await api<{ recalculated_items: number; open_issues_count: number }>(`/roofing/projects/${projectId}/recalculate`, { method: "POST" });
            await refreshRoofingIntelligence();
            say(`Recalculated ${res.recalculated_items} items · ${res.open_issues_count} open issues`);
          } : undefined}
          onResolveRoofIssue={isRoofing ? async (issueId, status) => {
            await api(`/roofing/issues/${issueId}/resolve`, { method: "POST", body: { status, resolution_note: "Resolved in Takeoff Studio" } });
            await refreshRoofingIntelligence();
          } : undefined}
          legendTree={!isRoofing ? <>
            {workflowLoadError && (
            <div className="wall-review-callout wall-review-error" role="alert">
              <span>{workflowLoadError}</span>
              {!processing && <button className="small" onClick={fetchWorkflow}>Reload</button>}
            </div>
          )}
            {renderTree("legend")}
          </> : undefined}
          floorsTree={renderTree("floors")} />
      </div>

      <QuantityDrawer trade={trade} floors={floors} classes={classes} currentId={sheetId} hidden={hidden} onShow={showTypes} open={listOpen} onOpen={setListOpen} onOpenPlan={openPlan}
        onExport={(kind) => void download(isRoofing ? `/roofing/projects/${projectId}/export.${kind}` : `/projects/${projectId}/export.${kind}`, kind === "pdf" ? "annotated-plans.pdf" : (isRoofing ? `roofing-takeoff.${kind}` : `takeoff.${kind}`))} />

      <footer className="statusbar" aria-live="polite">
        {planReady === false && <span className="small muted">Scale and tag marking start when the processing is done.</span>}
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
        <span>Length: <b>{sel && sel.kind === "linear" ? formatQty("linear", sel.quantity).split("  ")[0] : "–"}</b></span>
        <span>Area: <b>{sel && sel.kind === "area" ? formatQty("area", sel.quantity).split("  ")[0] : "–"}</b></span>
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
          {ALL_TOOLS.map((t) => <li key={t.id}><kbd>{t.key.toUpperCase()}</kbd> <b>{t.label}</b> <span className="muted">{t.hint}</span></li>)}
          <li><kbd>Ctrl+C</kbd> <kbd>Ctrl+V</kbd> <b>Copy and paste</b> <span className="muted">the selected wall or area, with its materials</span></li>
          <li><kbd>Ctrl+D</kbd> <b>Duplicate</b></li>
          <li><kbd>G</kbd> <b>Segment</b> <span className="muted">a measured line that is not a wall</span></li>
          <li><kbd>U</kbd> <b>Markup pen</b> <kbd>Y</kbd> <b>Highlighter</b> <kbd>N</kbd> <b>Note</b> <span className="muted">drawn on the plan, kept with the plan</span></li>
          <li><kbd>Del</kbd> <span className="muted">also deletes the selected markup</span></li>
          <li><kbd>[</kbd> <kbd>]</kbd> <b>Smaller / bigger</b> <span className="muted">by 10%, about the middle of the selected wall or area</span></li>
          <li><kbd>Del</kbd> <b>Delete</b> <kbd>Ctrl+Z</kbd> <b>Undo</b> <kbd>Ctrl+Shift+Z</kbd> <b>Redo</b></li>
          <li><kbd>0</kbd> <b>Fit the sheet</b> <kbd>Space</kbd>+drag <b>move around</b> <kbd>Shift</kbd> <b>straight lines</b></li>
          <li><kbd>+</kbd> <kbd>-</kbd> <b>Zoom in / out</b></li>
          <li><kbd>O</kbd> <b>Straight lines on/off</b> <kbd>D</kbd> <b>Double trace the selected wall</b> <kbd>P</kbd> <b>Show or hide the panel</b></li>
          <li><kbd>Enter</kbd> <b>After tracing a wall</b> <span className="muted">saves it as the wall type of the nearest tag, already chosen for you</span></li>
          <li><b>Right-click</b> <span className="muted">a wall for materials, double trace, copy, resize; the empty sheet for fill floor and paste</span></li>
        </ul>
        <button className="primary" onClick={onClose}>Close</button>
      </div>
    </div>
  );
}

/** A wall the estimator should look at: no wall type, the model asked for a review, or its verification found a problem. */
function needsWallReview(wall: WorkflowWall): boolean {
  return wall.requires_review || !(wall.review_tag || wall.wall_type) || (!!wall.annotation && !wall.annotation.boundaries.length) ||
    (!!wall.verification && (wall.verification.status === "needs_review" || wall.verification.issues.length > 0));
}

/** Distance from a point to a segment, in sheet pixels. */
function toSegment(p: Point, a: Point, b: Point): number {
  const dx = b[0] - a[0], dy = b[1] - a[1];
  const len = dx * dx + dy * dy;
  const t = len ? Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len)) : 0;
  return Math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy));
}

/** The wall type of a traced wall, read from the wall-tag mark printed nearest to it (within 15 ft), else the wall
 * type traced last. The estimator then only confirms it. */
function suggestTag(run: Point[], marks: WallOverlay[], known: string[], ppf: number | null | undefined,
  last: string | null): { tag: string; why: string } | null {
  const reach = (ppf || 20) * 15;
  let best: { tag: string; d: number } | null = null;
  for (const mark of marks) {
    if (!mark.tag || mark.removed || !mark.box || !known.includes(mark.tag)) continue;
    const c: Point = [(mark.box[0] + mark.box[2]) / 2, (mark.box[1] + mark.box[3]) / 2];
    let d = Infinity;
    for (let i = 1; i < run.length; i++) d = Math.min(d, toSegment(c, run[i - 1], run[i]));
    if (d < reach && (!best || d < best.d)) best = { tag: mark.tag, d };
  }
  if (best) return { tag: best.tag, why: `the ${best.tag} tag printed ${ppf ? `${(best.d / ppf).toFixed(0)} ft` : "next to"} from this wall` };
  if (last && known.includes(last)) return { tag: last, why: "the wall type you traced last" };
  return null;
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
