"use client";

/**
 * Roofing Plan Screen integrated into the shared Takeoff Studio.
 * Reuses shared Viewer, ToolsBar, FloatTools, LeftPanel, PlanBar, ViewerHeader, QuantityDrawer,
 * shared PDF/sheet scale, and `/sheets/{id}/items?trade=roofing`.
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
import ConfirmationManagerModal from "./components/ConfirmationManagerModal";
import RoofingBoqModal from "./components/RoofingBoqModal";
import RoofingConditions from "./components/RoofingConditions";
import RoofingRightPanel, { type RoofingRightTab } from "./components/RoofingRightPanel";
import RoofingTree from "./components/RoofingTree";
import { roofingApi, useRoofingConditionTypes } from "./lib/roofingApi";
import type { RoofingConditionType, RoofingMarkingProposal, RoofingWorkspaceBundle } from "./lib/types";
import "@/components/viewer/viewer-night.css";
import "@/components/viewer/viewer-studio.css";
import "./roofing.css";

const Viewer = dynamic(() => import("@/components/viewer/Viewer"), {
  ssr: false,
  loading: () => <div className="canvas-wrap"><PlanLoading /></div>,
});

const TRADE = "roofing";
const OF_TRADE = `?trade=${TRADE}`;
const MARK_COLORS = [
  { name: "Amber", hex: "#d97706" },
  { name: "Red", hex: "#dc2626" },
  { name: "Blue", hex: "#2563eb" },
  { name: "Green", hex: "#16a34a" },
  { name: "Black", hex: "#111827" },
];

interface Op {
  label: string;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
}
type Snapshot = { points: Point[]; holes: Point[][]; classification_id: string };
const snap = (it: TakeoffItem): Snapshot => ({ points: it.points, holes: it.holes || [], classification_id: it.classification_id });
const drawKind = (t: Tool): Kind | null => (t === "linear" || t === "area" || t === "count" ? t : t === "rect" ? "area" : null);

const HINTS: Partial<Record<Tool, string>> = {
  select: "Drag roof corners to edit · Alt+click to delete corner · Delete removes",
  linear: "Trace ridge, hip, valley, eave, rake, parapet or flashing",
  area: "Trace roof plane polygon or flat field membrane area",
  count: "Click each drain, scupper, downspout, skylight or penetration",
};

const BAR_HINTS: Partial<Record<Tool, string>> = {
  select: "Click a roof element to configure pitch, assembly, level, waste and approve.",
  linear: "Trace roof edge (ridge, hip, valley, eave, rake, parapet); double-click to finish.",
  area: "Click corners of roof plane polygon; double-click to close.",
  cutout: "Cut out skylights, hatches or HVAC curbs from the selected roof area.",
};

export default function RoofingWorkspace() {
  const { id: projectId, sheetId } = useParams<{ id: string; sheetId: string }>();
  return <RoofSheetWorkspace key={sheetId} projectId={projectId} sheetId={sheetId} />;
}

function RoofSheetWorkspace({ projectId, sheetId }: { projectId: string; sheetId: string }) {
  const [sheet, setSheet] = useState<Sheet | null>(null);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [classes, setClasses] = useState<Classification[]>([]);
  const [items, setItems] = useState<TakeoffItem[]>([]);
  const [bundle, setBundle] = useState<RoofingWorkspaceBundle | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [tool, setTool] = useState<Tool>("select");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [fitSignal, setFitSignal] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [sheetFailed, setSheetFailed] = useState(false);
  const [imageFailed, setImageFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [interpreting, setInterpreting] = useState(false);
  const [markingProposal, setMarkingProposal] = useState<RoofingMarkingProposal | null>(null);
  const [confirmModalOpen, setConfirmModalOpen] = useState(false);
  const [boqModalOpen, setBoqModalOpen] = useState(false);
  const [planReady, setPlanReady] = useState<boolean | null>(null);
  const gated = planReady !== true;

  const setup = useRoofingConditionTypes();
  useEffect(() => { rememberTrade(TRADE); }, []);

  useEffect(() => {
    if (!error) return;
    const t = window.setTimeout(() => setError(""), 8000);
    return () => window.clearTimeout(t);
  }, [error]);

  const say = (msg: string) => {
    setNotice(msg);
    window.setTimeout(() => setNotice((m) => (m === msg ? "" : m)), 4500);
  };

  const refreshWorkspace = useCallback(async () => {
    try {
      const [s, ws, cs, its] = await Promise.all([
        api<Sheet>(`/sheets/${sheetId}`),
        roofingApi.workspace(projectId),
        api<Classification[]>(`/projects/${projectId}/classifications${OF_TRADE}`),
        api<TakeoffItem[]>(`/sheets/${sheetId}/items${OF_TRADE}`),
      ]);
      setSheet(s);
      setBundle(ws);
      setClasses(cs);
      setItems(its);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [projectId, sheetId]);

  useEffect(() => {
    if (planReady === true) {
      void refreshWorkspace();
    }
  }, [planReady, refreshWorkspace]);

  useEffect(() => {
    let live = true;
    roofingApi.workspace(projectId)
      .then((ws) => Promise.all([
        api<Sheet>(`/sheets/${sheetId}`),
        api<Sheet[]>(`/projects/${projectId}/sheets`),
        api<Classification[]>(`/projects/${projectId}/classifications${OF_TRADE}`),
        api<TakeoffItem[]>(`/sheets/${sheetId}/items${OF_TRADE}`),
        Promise.resolve(ws),
      ]))
      .then(([s, all, cs, its, ws]) => {
        if (!live) return;
        setSheet(s);
        setSheets(all);
        setClasses(cs);
        setItems(its);
        setBundle(ws);
      })
      .catch((e) => {
        if (live) {
          setError((e as Error).message);
          setSheetFailed(true);
        }
      });
    return () => { live = false; };
  }, [projectId, sheetId]);

  const [tabs, setTabs] = useState<OpenTab[]>([]);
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
  const [showSide, setShowSide] = useState(true);
  const [ask, setAsk] = useState<{ kind: "calibrate"; pixels: number } | { kind: "resize" } | { kind: "note"; at: Point } | null>(null);
  const [ortho, setOrtho] = useState(false);
  const [snapPoints, setSnapPoints] = useState(true);
  const [showGrid, setShowGrid] = useState(false);
  const [snapGrid, setSnapGrid] = useState(false);
  const [leftOpen, setLeftOpen] = useState(true);
  const [leftTab, setLeftTab] = useState<LeftTab>("layers");
  const [rightTab, setRightTab] = useState<RoofingRightTab>("takeoff");
  const [locks, setLocks] = useState<Set<string>>(new Set());
  const [cursorAt, setCursorAt] = useState<Point | null>(null);
  const [zoomScale, setZoomScale] = useState(1);
  const [galleryOpen, setGalleryOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [markups, setMarkups] = useState<SheetMarkup[]>([]);
  const [selectedMarkupId, setSelectedMarkupId] = useState<string | null>(null);
  const [markIdx, setMarkIdx] = useState(0);
  const markColor = MARK_COLORS[markIdx].hex;
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [listOpen, setListOpen] = useState(false);
  const [cleanView, setCleanView] = useState(false);
  const [cleanBox, setCleanBox] = useState<[number, number, number, number] | null>(null);
  const [overlayId, setOverlayId] = useState<string | null>(null);
  const [overlayOpacity, setOverlayOpacity] = useState(35);
  const [overlayOpen, setOverlayOpen] = useState(false);
  const darkTheme = useTheme() === "dark";
  const imageInput = useRef<HTMLInputElement>(null);
  const router = useRouter();

  useEffect(() => {
    api<SheetMarkup[]>(`/sheets/${sheetId}/markups${OF_TRADE}`).then(setMarkups).catch(() => undefined);
  }, [sheetId]);

  useEffect(() => {
    if (!cleanView || !sheet || gated) { setCleanBox(null); return; }
    let live = true;
    api<{ box: [number, number, number, number] }>(`/sheets/${sheet.id}/clean-box`)
      .then((r) => { if (live) { setCleanBox(r.box); setFitSignal((n) => n + 1); } })
      .catch(() => { if (live) setCleanBox(null); });
    return () => { live = false; };
  }, [cleanView, sheet, gated]);

  const imageUrl = useApiImage(sheet && !gated ? `/sheets/${sheet.id}/image${cleanView ? "?clean=true&v=2" : ""}` : null, () => setImageFailed(true));
  const locked = busy || gated;

  // Undo/Redo stack
  const undoStack = useRef<Op[]>([]);
  const redoStack = useRef<Op[]>([]);
  const [, setHistVer] = useState(0);
  const bump = () => setHistVer((n) => n + 1);
  const record = (op: Op) => {
    undoStack.current.push(op);
    if (undoStack.current.length > 100) undoStack.current.shift();
    redoStack.current = [];
    bump();
  };

  const removeItems = async (ids: string[]) => {
    await Promise.all(ids.map((id) => api(`/items/${id}`, { method: "DELETE" })));
    setItems((xs) => xs.filter((x) => !ids.includes(x.id)));
    setSelectedId((sel) => (sel && ids.includes(sel) ? null : sel));
    await refreshWorkspace();
  };
  const restoreItems = async (ids: string[]) => {
    const back = await Promise.all(ids.map((id) => api<TakeoffItem>(`/items/${id}/restore`, { method: "POST" })));
    setItems((xs) => [...xs.filter((x) => !ids.includes(x.id)), ...back]);
    await refreshWorkspace();
  };
  const patchItem = async (id: string, body: Partial<Snapshot>) => {
    const it = await api<TakeoffItem>(`/items/${id}`, { method: "PATCH", body });
    setItems((xs) => xs.map((x) => (x.id === id ? it : x)));
    await refreshWorkspace();
    return it;
  };
  const recordCreate = (label: string, created: TakeoffItem[]) => {
    const ids = created.map((c) => c.id);
    if (!ids.length) return;
    record({ label, undo: async () => removeItems(ids), redo: () => restoreItems(ids) });
  };
  function step(dir: "undo" | "redo") {
    const from = dir === "undo" ? undoStack.current : redoStack.current;
    const to = dir === "undo" ? redoStack.current : undoStack.current;
    const op = from.pop();
    if (!op) return;
    void (dir === "undo" ? op.undo() : op.redo()).then(() => { to.push(op); bump(); }).catch((e) => setError((e as Error).message));
  }

  const active = classes.find((c) => c.id === activeId) || null;
  const chooseTool = useCallback((t: Tool) => {
    if (t === "calibrate" && locked) return;
    setTool(t);
    if (t !== "select") setSelectedMarkupId(null);
    if (t !== "cutout") setSelectedId(null);
    const kind = drawKind(t);
    if (kind && active?.kind !== kind) {
      setActiveId(classes.find((c) => c.kind === kind)?.id || null);
    }
  }, [active, locked, classes]);

  const chooseClass = (c: Classification) => {
    setActiveId(c.id);
    setTool(c.kind);
    setSelectedId(null);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = document.activeElement;
      if (el && ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName)) return;
      if (keysBelongToPopup(e)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = ALL_TOOLS.find((x) => x.key === e.key.toLowerCase());
      if (t) chooseTool(t.id);
      if (e.key === "0") setFitSignal((n) => n + 1);
      if (e.key === "?") setHelpOpen(true);
      if (e.key.toLowerCase() === "o") setOrtho((v) => !v);
      if (e.key === "+" || e.key === "=") setZoomSignal({ n: Date.now(), factor: 1.25 });
      if (e.key === "-") setZoomSignal({ n: Date.now(), factor: 0.8 });
      if (e.key.toLowerCase() === "p") setShowSide((v) => !v);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [chooseTool]);

  async function addCondition(type: RoofingConditionType, name: string) {
    setBusy(true);
    try {
      const made = await api<Classification>(`/projects/${projectId}/classifications`, {
        body: { trade: TRADE, name, kind: type.kind, color: type.color, tag: type.key, waste_pct: 0 },
      });
      setClasses((cs) => [...cs, made]);
      setActiveId(made.id);
      setTool(type.kind);
      setSelectedId(null);
      say(`${made.name} added. ${type.hint}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function removeCondition(c: Classification) {
    if (!window.confirm(`Delete "${c.name}" and its Roofing markings across all sheets?`)) return;
    setBusy(true);
    try {
      await api(`/classifications/${c.id}`, { method: "DELETE" });
      await refreshWorkspace();
      if (activeId === c.id) setActiveId(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function createItem(points: Point[]) {
    if (!sheet) return;
    let target = active;
    if (!target) {
      const drawK = drawKind(tool) || "area";
      const defaultTag = drawK === "area" ? "roof_field" : drawK === "count" ? "roof_drain" : "ridge";
      target = classes.find((c) => c.kind === drawK) || null;
      if (!target) {
        target = await api<Classification>(`/projects/${projectId}/classifications`, {
          body: {
            trade: TRADE,
            name: drawK === "area" ? "Roof Area" : drawK === "count" ? "Roof Penetration" : "Roof Edge",
            kind: drawK,
            tag: defaultTag,
            color: "#d97706",
            waste_pct: 0,
          },
        });
        setClasses((cs) => [...cs, target!]);
        setActiveId(target.id);
      }
    }
    try {
      const made = await api<TakeoffItem>(`/sheets/${sheet.id}/items`, {
        body: { classification_id: target.id, points },
      });
      setItems((xs) => [...xs, made]);
      setSelectedId(made.id);
      recordCreate("draw", [made]);
      await refreshWorkspace();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function updateItem(id: string, patch: { points?: Point[]; holes?: Point[][]; classification_id?: string }) {
    const before = items.find((x) => x.id === id);
    if (!before) return;
    const prev = snap(before);
    setItems((xs) => xs.map((x) => (x.id === id ? { ...x, ...patch } : x)));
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

  async function deleteItem(id: string) {
    setItems((xs) => xs.filter((x) => x.id !== id));
    setSelectedId(null);
    try {
      await api(`/items/${id}`, { method: "DELETE" });
      record({ label: "delete", undo: () => restoreItems([id]), redo: () => removeItems([id]) });
      await refreshWorkspace();
    } catch (e) {
      setError((e as Error).message);
      await refreshWorkspace();
    }
  }

  async function cutout(points: Point[]) {
    const sel = items.find((x) => x.id === selectedId);
    if (!sel || sel.kind !== "area") {
      setError("Select a roof polygon first, then press X and draw the cutout.");
      return;
    }
    await updateItem(sel.id, { holes: [...(sel.holes || []), points] });
  }

  async function pasteItem(sourceId?: string, at?: Point) {
    const source = items.find((x) => x.id === (sourceId || clipboard));
    if (!source) return;
    const k = sourceId ? 1 : pasteStep + 1;
    const dx = at ? at[0] - source.points[0][0] : 30 * k;
    const dy = at ? at[1] - source.points[0][1] : 30 * k;
    try {
      const copy = await api<TakeoffItem>(`/items/${source.id}/duplicate`, { method: "POST", body: { dx, dy } });
      setItems((xs) => [...xs, copy]);
      setSelectedId(copy.id);
      if (!sourceId) setPasteStep(k);
      recordCreate("paste", [copy]);
      await refreshWorkspace();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function updateScale(values: Partial<Pick<Sheet, "pixels_per_foot" | "scale_text" | "scale_source">> = {}) {
    setBusy(true);
    setError("");
    try {
      const s = await api<Sheet>(`/sheets/${sheetId}`, { method: "PATCH", body: { ...values, scale_verified: true } });
      setSheet(s);
      await refreshWorkspace();
      return true;
    } catch (reason) {
      setError((reason as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function applyCalibration(pixelLength: number, answer: string): Promise<string | null> {
    const feet = parseFeet(answer);
    if (!feet) return `"${answer}" is not a length (try 10' or 12'6").`;
    const ok = await updateScale({ pixels_per_foot: pixelLength / feet, scale_text: `Calibrated (${answer})`, scale_source: "calibrated" });
    if (ok) setTool("select");
    return ok ? null : "Could not save calibrated scale.";
  }

  async function handleAnalyzeSheet() {
    if (!sheet) return;
    setAnalyzing(true);
    try {
      const res = await roofingApi.analyzeSheet(sheet.id, true);
      await refreshWorkspace();
      if (res.ai_error) {
        say(`Deterministic extraction saved (${res.deterministic_entities} entities). AI returned ${res.ai_status}.`);
      } else {
        say(`Sheet analyzed: ${res.deterministic_entities} deterministic + ${res.ai_entities} AI entities.`);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setAnalyzing(false);
    }
  }

  async function handleInterpretSelected(it: TakeoffItem) {
    if (!sheet) return;
    setInterpreting(true);
    try {
      const prop = await roofingApi.interpretMarking(sheet.id, { points: it.points, kind: it.kind, tool });
      setMarkingProposal(prop);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setInterpreting(false);
    }
  }

  async function handleApplyProposal(it: TakeoffItem, prop: RoofingMarkingProposal) {
    try {
      await roofingApi.updateItemConfig(it.id, {
        condition_type: prop.condition_type,
        edge_role: prop.edge_role,
        scope: prop.scope,
        pitch: prop.suggested_pitch || undefined,
        parapet_height_ft: prop.suggested_parapet_height_ft ?? undefined,
        ai_suggestion: prop as unknown as Record<string, unknown>,
      });
      setMarkingProposal(null);
      await refreshWorkspace();
      say(`Applied proposal "${prop.component}" and recalculated.`);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const addMarkup = async (body: { kind: MarkupKind | "image"; points: Point[]; text?: string; data?: string }) => {
    try {
      const made = await api<SheetMarkup>(`/sheets/${sheetId}/markups${OF_TRADE}`, { body: { ...body, color: markColor } });
      setMarkups((xs) => [...xs, made]);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const deleteMarkup = async (id: string) => {
    try {
      await api(`/markups/${id}`, { method: "DELETE" });
      setMarkups((xs) => xs.filter((x) => x.id !== id));
      setSelectedMarkupId((sel) => (sel === id ? null : sel));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const sheetMeta = bundle?.sheets_meta.find((m) => m.sheet_id === sheetId) || null;
  const idx = sheets.findIndex((s) => s.id === sheetId);
  const presetValue = sheet && sheet.scale_source !== "calibrated"
    ? SCALE_PRESETS.find((p) => sheet.pixels_per_foot && Math.abs(p.inchesPerFoot * sheet.dpi - sheet.pixels_per_foot) < 0.01)?.label || ""
    : "";

  const drawerFloors: SheetSummary[] | null = useMemo(() => {
    if (!sheets.length) return null;
    const calcs = bundle?.calculations || [];
    const bySheet = new Map<string, SheetSummary["rows"]>();
    for (const s of sheets) bySheet.set(s.id, []);
    for (const cls of classes) {
      const mine = calcs.filter((c) => c.sheet_id === sheetId && items.some((it) => it.id === c.item_id && it.classification_id === cls.id));
      if (!mine.length) continue;
      const tot = mine.reduce((sum, c) => sum + (c.total_quantity || 0), 0);
      bySheet.get(sheetId)?.push({
        classification_id: cls.id,
        name: cls.name,
        tag: cls.tag,
        kind: cls.kind,
        color: cls.color,
        item_count: mine.length,
        length_ft: cls.kind === "linear" ? tot : 0,
        area_sqft: cls.kind === "area" ? tot : 0,
        count: cls.kind === "count" ? tot : 0,
        waste_pct: mine[0]?.waste_pct || 0,
      } as never);
    }
    return sheets.map((s) => ({ sheet_id: s.id, number: s.number, title: s.title, rows: bySheet.get(s.id) || [] }));
  }, [sheets, bundle?.calculations, classes, items, sheetId]);

  const showTypes = (ids: string[], show: boolean) => {
    setHidden((h) => {
      const n = new Set(h);
      for (const id of ids) if (show) n.delete(id); else n.add(id);
      return n;
    });
  };

  const openPlan = (id: string) => {
    const s = sheets.find((x) => x.id === id);
    if (s) addTab(projectId, { sheetId: id, label: `${s.number} ${s.title || ""}`.trim() });
    router.push(sheetHref(projectId, id, TRADE));
  };

  const reportActions: RibbonAction[] = [
    { id: "r-boq", label: "BOQ Dialog", icon: "list", run: () => setBoqModalOpen(true), hint: "Open interactive Roofing BOQ" },
    { id: "r-excel", label: "9-Sheet Excel", icon: "excel", run: () => void downloadFile(`/projects/${projectId}/export.xlsx${OF_TRADE}`, "roofing_takeoff.xlsx"), hint: "Download 9-sheet Roofing BOQ workbook" },
    { id: "r-csv", label: "Takeoff CSV", icon: "list", run: () => void downloadFile(`/projects/${projectId}/export.csv${OF_TRADE}`, "roofing_takeoff.csv"), hint: "Download Roofing BOQ CSV" },
    { id: "print", label: "Print", icon: "print", run: () => window.print(), hint: "Print current plan" },
  ];

  const menus: RibbonTab[] = [
    { name: "Project", groups: [
      { name: "Project", actions: [
        { id: "to-project", label: "Project page", icon: "back", hint: "Back to project", run: () => router.push(`/projects/${projectId}`) },
        { id: "confirm-mgr", label: "Confirmations", icon: "check", hint: "Rules, Products, Assemblies & Levels", run: () => setConfirmModalOpen(true) },
        { id: "s-theme", label: darkTheme ? "Light theme" : "Dark theme", icon: "gear", run: flipTheme, hint: "Switch theme" },
      ] },
    ] },
    { name: "Plans", groups: [
      { name: "Plans", actions: [
        { id: "gallery", label: "All plans", icon: "sheets", on: galleryOpen, run: () => setGalleryOpen(true), hint: "All project sheets" },
        { id: "m-verify", label: "Verify scale", icon: "check", disabled: locked || !sheet?.pixels_per_foot, run: () => void updateScale(), hint: "Verify current scale" },
        { id: "overlay", label: "Overlay", icon: "layers", on: overlayId !== null, run: () => setOverlayOpen(true), hint: "Overlay another sheet" },
      ] },
    ] },
    { name: "Assemblies", groups: [
      { name: "Roofing Takeoff", actions: [
        { id: "t-poly", label: "Roof Plane", key: "A", icon: "area", on: tool === "area", run: () => chooseTool("area"), hint: "Draw roof plane polygon" },
        { id: "t-line", label: "Roof Edge", key: "L", icon: "wall", on: tool === "linear", run: () => chooseTool("linear"), hint: "Trace ridge, hip, valley, eave, rake, parapet" },
        { id: "t-count", label: "Accessory", key: "C", icon: "count", on: tool === "count", run: () => chooseTool("count"), hint: "Count drains, scuppers, skylights, downspouts" },
        { id: "t-cutout", label: "Cutout", key: "X", icon: "cutout", on: tool === "cutout", run: () => chooseTool("cutout"), hint: "Cut opening/curb out of roof area" },
        { id: "undo", label: "Undo", key: "Ctrl+Z", icon: "undo", disabled: !undoStack.current.length, run: () => step("undo"), hint: "Undo" },
        { id: "redo", label: "Redo", key: "Ctrl+Shift+Z", icon: "redo", disabled: !redoStack.current.length, run: () => step("redo"), hint: "Redo" },
      ] },
    ] },
    { name: "Takeoff", current: true, hint: "Roofing Takeoff", run: () => undefined },
    { name: "Quantities", on: listOpen, hint: "Toggle quantity drawer", run: () => setListOpen((v) => !v) },
    { name: "BOQ", hint: "Open Roofing BOQ & 9-Sheet Export", run: () => setBoqModalOpen(true) },
    { name: "Reports", plain: true, hint: "Exports & Reports", groups: [{ name: "Reports", actions: reportActions }] },
  ];

  const overlaySheet = sheets.find((s) => s.id === overlayId && s.id !== sheetId) || null;
  const overlayUrl = useApiImage(overlaySheet ? `/sheets/${overlaySheet.id}/image` : null);

  return (
    <div className="viewer-shell">
      <ProcessingPopup projectId={projectId} modal onDone={setPlanReady}>
        <ViewerHeader projectId={projectId} tabs={menus} onSearch={() => undefined} onHelp={() => setHelpOpen(true)} />
      </ProcessingPopup>

      <PlanBar
        projectId={projectId}
        sheet={sheet}
        activeId={sheetId}
        tabs={tabs}
        onClose={closeTab}
        clean={cleanView}
        onClean={() => { setCleanView((v) => !v); setFitSignal((n) => n + 1); }}
        onAddPlan={() => setGalleryOpen(true)}
        canUndo={undoStack.current.length > 0}
        canRedo={redoStack.current.length > 0}
        onUndo={() => step("undo")}
        onRedo={() => step("redo")}
        onShare={() => {
          void navigator.clipboard?.writeText(window.location.href);
          say("Plan link copied.");
        }}
        exports={reportActions.filter((a) => a.id === "r-excel" || a.id === "r-csv")}
      />

      <ToolsBar
        tool={tool}
        onChoose={chooseTool}
        locked={locked}
        ortho={ortho}
        onOrtho={() => setOrtho((v) => !v)}
        snapPoints={snapPoints}
        onSnapPoints={() => setSnapPoints((v) => !v)}
        grid={showGrid}
        onGrid={() => setShowGrid((v) => !v)}
        snapGrid={snapGrid}
        onSnapGrid={() => setSnapGrid((v) => !v)}
        onAutoCount={() => void handleAnalyzeSheet()}
        autoCountDisabled={locked || analyzing}
        hints={BAR_HINTS}
        auto={{ label: analyzing ? "Analyzing…" : "AI Sheet", title: "Run Roofing AI extraction on this sheet", disabledTitle: "Wait for PDF processing" }}
        scaleText={sheet?.pixels_per_foot ? sheet.scale_text || "Custom" : "Not set"}
        presetValue={presetValue}
        onPreset={(label) => {
          const p = SCALE_PRESETS.find((x) => x.label === label);
          if (p && sheet) void updateScale({ pixels_per_foot: sheet.dpi * p.inchesPerFoot, scale_text: p.label, scale_source: "preset" });
        }}
        onVerify={() => void updateScale()}
        verifyDisabled={locked || !sheet?.pixels_per_foot}
      />

      <input
        ref={imageInput}
        type="file"
        accept="image/*"
        hidden
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (!f || !sheet) return;
          const reader = new FileReader();
          reader.onload = () => {
            void addMarkup({ kind: "image", points: [[100, 100], [400, 300]], data: String(reader.result) });
          };
          reader.readAsDataURL(f);
          e.target.value = "";
        }}
      />

      <div className="viewer-body">
        {ask?.kind === "calibrate" && (
          <ValuePrompt
            title="Set the scale"
            message="What is the real length of the line you drew?"
            placeholder={`10'-0"`}
            examples={[`10'`, `12'6"`, `24.5`]}
            submitLabel="Set scale"
            onCancel={() => setAsk(null)}
            onSubmit={(val) => {
              const px = ask.pixels;
              void applyCalibration(px, val).then((err) => { if (!err) setAsk(null); else setError(err); });
              return null;
            }}
          />
        )}
        {ask?.kind === "note" && (
          <ValuePrompt
            title="Add Roofing Note"
            message="Type note text"
            placeholder="Check parapet flashing height"
            examples={["Verify 6:12 slope", "Drain RD-1"]}
            submitLabel="Add note"
            onCancel={() => setAsk(null)}
            onSubmit={(val) => {
              if (!val.trim()) return "Type note text.";
              const at = ask.at;
              setAsk(null);
              void addMarkup({ kind: "note", points: [at], text: val.trim() });
              return null;
            }}
          />
        )}

        <div className="stage">
          <LeftPanel
            open={leftOpen}
            onOpen={setLeftOpen}
            tab={leftTab}
            onTab={setLeftTab}
            sheets={sheets}
            currentId={sheetId}
            onOpenPlan={openPlan}
            classes={classes}
            items={items}
            hidden={hidden}
            onShow={showTypes}
            locks={locks}
            wallTools={false}
            words={{ linear: "Edges / Flashing", empty: "No Roofing conditions yet." }}
            onLock={(id, lock) => setLocks((l) => { const n = new Set(l); if (lock) n.add(id); else n.delete(id); return n; })}
            selectedId={selectedId}
            onSelectItem={(id) => { setTool("select"); setSelectedId(id); setShowSide(true); }}
            onHome={() => router.push("/home")}
            onGallery={() => setGalleryOpen(true)}
          />

          {galleryOpen && <PlanGallery sheets={sheets} currentId={sheetId} projectId={projectId} onClose={() => setGalleryOpen(false)} />}

          {sheet && planReady ? (
            <Viewer
              imageUrl={imageUrl}
              fitBox={cleanView ? cleanBox : null}
              imageFailed={imageFailed}
              width={sheet.width}
              height={sheet.height}
              ppf={sheet.pixels_per_foot}
              items={items.filter((x) => !hidden.has(x.classification_id))}
              classifications={classes}
              active={active}
              tool={tool}
              selectedId={selectedId}
              onSelect={(id) => {
                if (id && locks.has(items.find((x) => x.id === id)?.classification_id || "")) return;
                setSelectedId(id);
                setSelectedMarkupId(null);
                setMarkingProposal(null);
              }}
              onCreate={createItem}
              onDelete={deleteItem}
              onCalibrate={(px) => setAsk({ kind: "calibrate", pixels: px })}
              fitSignal={fitSignal}
              ortho={ortho}
              snapPoints={snapPoints}
              grid={showGrid}
              snapGrid={snapGrid}
              wallOverlays={[]}
              hints={HINTS}
              onWallMenu={(id, x, y, at) => { setSelectedId(id); setItemMenu({ id, x, y, at }); }}
              onStageMenu={(x, y, at) => { setItemMenu(null); setStageMenu({ x, y, at }); }}
              onNotice={setError}
              zoomSignal={zoomSignal}
              onCursor={setCursorAt}
              onZoom={setZoomScale}
              showDetections={false}
              showAnnotations={false}
              selectedWallId={null}
              marker={null}
              onUpdate={updateItem}
              onCutout={cutout}
              markups={markups}
              selectedMarkupId={selectedMarkupId}
              onMarkupSelect={(id) => { setSelectedMarkupId(id); setSelectedId(null); }}
              onMarkup={(kind, pts) => { if (kind === "note") setAsk({ kind: "note", at: pts[0] }); else void addMarkup({ kind, points: pts }); }}
              onDeleteMarkup={(id) => void deleteMarkup(id)}
              markColor={markColor}
              overlay={overlaySheet && overlayUrl ? { url: overlayUrl, width: overlaySheet.width, height: overlaySheet.height, opacity: overlayOpacity / 100 } : null}
            />
          ) : (
            <div className="canvas-wrap"><PlanLoading failed={sheetFailed} /></div>
          )}

          {sheet && !sheet.pixels_per_foot && (
            <div className="scale-banner" role="status"><Icon name="alert" size={16} /> This sheet has no scale. Pick a preset or Calibrate.</div>
          )}

          <FloatTools
            tool={tool}
            onTool={chooseTool}
            layersOpen={leftOpen && leftTab === "layers"}
            onLayers={() => { if (leftOpen && leftTab === "layers") setLeftOpen(false); else { setLeftTab("layers"); setLeftOpen(true); } }}
            overlayOn={overlayId !== null}
            onOverlay={() => setOverlayOpen(true)}
            colour={markColor}
            onColour={() => setMarkIdx((i) => (i + 1) % MARK_COLORS.length)}
            onFit={() => setFitSignal((n) => n + 1)}
          />

          <ViewBar
            tool={tool}
            onTool={chooseTool}
            index={idx}
            count={sheets.length}
            onPrev={() => idx > 0 && openPlan(sheets[idx - 1].id)}
            onNext={() => idx >= 0 && idx < sheets.length - 1 && openPlan(sheets[idx + 1].id)}
            percent={Math.round(zoomScale * 100)}
            onZoomTo={(p) => setZoomSignal({ n: Date.now(), to: p / 100 })}
            onZoomBy={(factor) => setZoomSignal({ n: Date.now(), factor })}
            onFit={() => setFitSignal((n) => n + 1)}
            onGallery={() => setGalleryOpen((v) => !v)}
            canAct={!!selectedId || !!selectedMarkupId}
            onComment={() => chooseTool("note")}
            onErase={() => { if (selectedId) void deleteItem(selectedId); else if (selectedMarkupId) void deleteMarkup(selectedMarkupId); }}
            onResize={() => undefined}
          />
        </div>

        {itemMenu && (() => {
          const id = itemMenu.id;
          const entries: MenuEntry[] = [
            { label: "Copy", icon: "copy" as const, onClick: () => { setClipboard(id); setPasteStep(0); } },
            { label: "Duplicate", icon: "paste" as const, onClick: () => void pasteItem(id) },
            { divider: true as const },
            { label: "Delete", icon: "trash" as const, danger: true, onClick: () => void deleteItem(id) },
          ];
          return <ContextMenu x={itemMenu.x} y={itemMenu.y} entries={entries} onClose={() => setItemMenu(null)} />;
        })()}

        {stageMenu && (
          <ContextMenu
            x={stageMenu.x}
            y={stageMenu.y}
            onClose={() => setStageMenu(null)}
            entries={[
              { label: "Draw Roof Plane", icon: "area", onClick: () => chooseTool("area") },
              { label: "Trace Roof Edge", icon: "wall", onClick: () => chooseTool("linear") },
              { label: "Paste", icon: "paste", disabled: !clipboard, onClick: () => void pasteItem(undefined, stageMenu.at) },
            ]}
          />
        )}

        {notice && <div className="toast-info" role="status">{notice}</div>}
        {error && (
          <div className="toast-error" role="alert">
            <Icon name="alert" size={16} />
            <span style={{ flex: 1 }}>{error}</span>
            <button className="ghost icon small" onClick={() => setError("")} aria-label="Dismiss"><Icon name="close" size={14} /></button>
          </div>
        )}

        {helpOpen && (
          <div className="po-backdrop" onClick={() => setHelpOpen(false)}>
            <div className="po-card" onClick={(e) => e.stopPropagation()}>
              <h2>Roofing Takeoff Shortcuts</h2>
              <p className="xs muted">A: Roof Plane · L: Edge/Flashing · C: Accessories · X: Cutout · V: Select · P: Toggle Panel</p>
              <button className="primary" onClick={() => setHelpOpen(false)}>Close</button>
            </div>
          </div>
        )}

        <button type="button" className={`side-arrow ${showSide ? "open" : ""}`} onClick={() => setShowSide((v) => !v)} aria-expanded={showSide} title="Toggle panel">
          <i aria-hidden="true" />
        </button>

        <RoofingRightPanel
          open={showSide}
          tab={rightTab}
          onTab={setRightTab}
          sheet={sheet}
          sheetMeta={sheetMeta}
          locked={locked}
          items={items}
          classes={classes}
          conditionTypes={setup?.types || []}
          pitchOptions={setup?.pitch_options || []}
          scopes={setup?.scopes || ["new", "demo", "existing_to_remain"]}
          levels={bundle?.levels || []}
          assemblies={bundle?.assemblies || []}
          itemConfigs={bundle?.item_configs || []}
          calculations={bundle?.calculations || []}
          openIssues={bundle?.open_issues || []}
          ruleProfile={bundle?.rule_profile || null}
          selectedId={selectedId}
          analyzing={analyzing}
          interpreting={interpreting}
          markingProposal={markingProposal}
          onVerifyScale={() => void updateScale()}
          onPresetScale={(label) => {
            const p = SCALE_PRESETS.find((x) => x.label === label);
            if (p && sheet) void updateScale({ pixels_per_foot: sheet.dpi * p.inchesPerFoot, scale_text: p.label, scale_source: "preset" });
          }}
          onCalibrate={() => chooseTool("calibrate")}
          onAnalyzeSheet={() => void handleAnalyzeSheet()}
          onInterpretSelected={(it) => void handleInterpretSelected(it)}
          onApplyProposal={handleApplyProposal}
          onDismissProposal={() => setMarkingProposal(null)}
          onOpenConfirmManager={() => setConfirmModalOpen(true)}
          onOpenBoq={() => setBoqModalOpen(true)}
          onRecalculate={async () => {
            await roofingApi.recalculate(projectId);
            await refreshWorkspace();
          }}
          onRefreshWorkspace={refreshWorkspace}
          onError={setError}
          conditionsNode={
            <RoofingConditions
              types={setup?.types || []}
              conditions={classes}
              activeId={activeId}
              busy={busy}
              onAdd={addCondition}
              onPick={chooseClass}
              onDelete={removeCondition}
            />
          }
          treeNode={
            <RoofingTree
              sheets={sheets}
              sheetsMeta={bundle?.sheets_meta || []}
              levels={bundle?.levels || []}
              classes={classes}
              items={items}
              itemConfigs={bundle?.item_configs || []}
              calculations={bundle?.calculations || []}
              currentId={sheetId}
              selectedId={selectedId}
              hidden={hidden}
              onShow={showTypes}
              onOpenPlan={openPlan}
              onSelectPiece={(id) => { setTool("select"); setSelectedId(id); setRightTab("takeoff"); }}
              onDraw={chooseClass}
            />
          }
        />
      </div>

      {confirmModalOpen && (
        <ConfirmationManagerModal
          projectId={projectId}
          ruleProfile={bundle?.rule_profile || null}
          levels={bundle?.levels || []}
          products={bundle?.products || []}
          assemblies={bundle?.assemblies || []}
          openIssues={bundle?.open_issues || []}
          pitchOptions={setup?.pitch_options || []}
          onClose={() => setConfirmModalOpen(false)}
          onRefresh={refreshWorkspace}
          onError={setError}
        />
      )}

      {boqModalOpen && (
        <RoofingBoqModal
          projectId={projectId}
          onClose={() => setBoqModalOpen(false)}
          onError={setError}
        />
      )}

      {overlayOpen && (
        <div className="po-backdrop" onClick={() => setOverlayOpen(false)}>
          <div className="po-card" style={{ textAlign: "left" }} onClick={(e) => e.stopPropagation()}>
            <h2>Overlay Sheet</h2>
            <label className="check"><input type="radio" name="ov" checked={overlayId === null} onChange={() => setOverlayId(null)} /> Off</label>
            {sheets.filter((s) => s.id !== sheetId).map((s) => (
              <label key={s.id} className="check"><input type="radio" name="ov" checked={overlayId === s.id} onChange={() => setOverlayId(s.id)} /> {s.number} {s.title}</label>
            ))}
            <input type="range" min={10} max={70} value={overlayOpacity} onChange={(e) => setOverlayOpacity(Number(e.target.value))} />
            <button className="primary" onClick={() => setOverlayOpen(false)}>Done</button>
          </div>
        </div>
      )}

      <QuantityDrawer
        floors={drawerFloors}
        classes={classes}
        currentId={sheetId}
        hidden={hidden}
        onShow={showTypes}
        open={listOpen}
        onOpen={setListOpen}
        onOpenPlan={openPlan}
        words={{ linear: "Edges / Flashing", type: "Condition", empty: "Nothing measured for Roofing yet." }}
        onExport={(kind) => {
          if (kind === "pdf") { setError("Use Export 9-Sheet Excel or CSV for Roofing BOQ."); return; }
          void downloadFile(`/projects/${projectId}/export.${kind}${OF_TRADE}`, `roofing_takeoff.${kind}`);
        }}
      />

      <footer className="statusbar" aria-live="polite">
        <span className="scale-ctl">
          Scale: <b className="sb-scale">{sheet?.pixels_per_foot ? sheet.scale_text || "Custom" : "Not set"}</b>
          <button type="button" className="small" disabled={locked} onClick={() => chooseTool("calibrate")}>
            <Icon name="calibrate" size={13} /> Calibrate
          </button>
        </span>
        <span className="sb-sep" aria-hidden="true" />
        <span>Sheet {idx + 1} of {sheets.length}</span>
        <span className="sb-sep" aria-hidden="true" />
        <span>{items.length} elements</span>
        <span className="spacer" />
        <span>Cursor X: <b>{cursorAt && sheet?.pixels_per_foot ? `${(cursorAt[0] / sheet.pixels_per_foot).toFixed(2)} ft` : "–"}</b></span>
        <span>Y: <b>{cursorAt && sheet?.pixels_per_foot ? `${(cursorAt[1] / sheet.pixels_per_foot).toFixed(2)} ft` : "–"}</b></span>
        {selectedId && (() => {
          const it = items.find((x) => x.id === selectedId);
          return it ? <span>Selected: <b>{formatQty(it.kind, it.quantity)}</b></span> : null;
        })()}
      </footer>
    </div>
  );
}
