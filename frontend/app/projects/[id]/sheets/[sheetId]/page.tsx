"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Tool } from "@/components/viewer/Viewer";
import { AiExtractModal, useAiRun, useAiStatus } from "@/components/ai/Ai";
import AutoReview, { ftIn, type AutoReviewState, type FoundDoor, type FoundRoom } from "@/components/viewer/AutoReview";
import Icon, { type IconName } from "@/components/layout/Icon";
import ProofPanel from "@/components/viewer/ProofPanel";
import WallReview, { applyAiDecisions, wallStyle, type DetectedWall, type WallReviewState } from "@/components/viewer/WallReview";
import { api, useAuthedImage, useRequireAuth } from "@/lib/api";
import { formatQty, parseFeet, SCALE_PRESETS } from "@/lib/geometry";
import type { Classification, Kind, Point, Sheet, TakeoffItem } from "@/lib/types";

const Viewer = dynamic(() => import("@/components/viewer/Viewer"), { ssr: false });

const TOOLS: { id: Tool; label: string; key: string; icon: IconName; group: "nav" | "measure" | "scale" | "auto"; hint: string }[] = [
  { id: "select", label: "Select", key: "v", icon: "select", group: "nav", hint: "Select, move corners, delete" },
  { id: "pan", label: "Pan", key: "h", icon: "pan", group: "nav", hint: "Move around the sheet" },
  { id: "linear", label: "Wall", key: "l", icon: "wall", group: "measure", hint: "Measure a wall run" },
  { id: "area", label: "Area", key: "a", icon: "area", group: "measure", hint: "Measure a ceiling or area" },
  { id: "count", label: "Count", key: "c", icon: "count", group: "measure", hint: "Count doors, fixtures and the like" },
  { id: "cutout", label: "Cutout", key: "x", icon: "cutout", group: "measure", hint: "Cut a hole out of the selected area" },
  { id: "calibrate", label: "Calibrate", key: "k", icon: "calibrate", group: "scale", hint: "Set the scale from a known length" },
  { id: "region", label: "Pick area", key: "r", icon: "ai", group: "auto", hint: "Box an area to detect in, or a legend or schedule for AI to read" },
];

/** One undoable step. Deletes are soft on the server, so undo restores the same item with its proof. */
interface Op {
  label: string;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
}
type Snapshot = { points: Point[]; holes: Point[][]; classification_id: string };
const snap = (it: TakeoffItem): Snapshot => ({ points: it.points, holes: it.holes || [], classification_id: it.classification_id });

type DetectRun = {
  id: string; kind: string; status: string; error: string | null;
  result: { walls?: DetectedWall[]; rejected?: DetectedWall[]; rooms?: FoundRoom[]; doors?: FoundDoor[];
            stats?: Record<string, number>; notes?: string } | null;
};
const DETECT_KINDS: Record<string, string> = { wall_detect: "walls", room_detect: "rooms", door_detect: "doors" };

const isDrawTool = (t: Tool): t is Kind => t === "linear" || t === "area" || t === "count";

export default function SheetViewerPage() {
  const ready = useRequireAuth();
  const { id: projectId, sheetId } = useParams<{ id: string; sheetId: string }>();
  const [sheet, setSheet] = useState<Sheet | null>(null);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [classes, setClasses] = useState<Classification[]>([]);
  const [items, setItems] = useState<TakeoffItem[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [tool, setTool] = useState<Tool>("pan");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [fitSignal, setFitSignal] = useState(0);
  const [error, setError] = useState("");
  const [region, setRegion] = useState<[number, number, number, number] | null>(null);
  const [aiRunId, setAiRunId] = useState<string | null>(null);
  const aiStatus = useAiStatus();
  const [review, setReview] = useState<WallReviewState | null>(null);
  const [detecting, setDetecting] = useState(false);
  const [marker, setMarker] = useState<Point | null>(null);
  const [auto, setAuto] = useState<AutoReviewState | null>(null);
  const [sideTab, setSideTab] = useState<"conditions" | "items">("conditions");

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

  // ---------- detection results: fresh from a button, or saved by a run over many sheets ----------
  const [pending, setPending] = useState<Record<string, DetectRun>>({});
  const settle = (runId: string) =>
    setPending((p) => Object.fromEntries(Object.entries(p).filter(([, r]) => r.id !== runId)));
  async function discardRun(runId: string) {
    settle(runId);
    try { await api(`/ai/runs/${runId}/dismiss`, { method: "POST" }); } catch { /* already applied or gone */ }
  }
  function openable(run: DetectRun, what: string, list: unknown[] | undefined) {
    if (run.status !== "done" || !run.result) throw new Error(run.error || `${what} detection failed`);
    if (!list?.length) {
      setError(run.result.notes || `No ${what.toLowerCase()} found.`);
      return false;
    }
    setRegion(null);
    setTool("select");
    setSelectedId(null);
    return true;
  }
  function showRooms(run: DetectRun) {
    const rooms = run.result?.rooms;
    if (!openable(run, "Rooms", rooms) || !rooms) return;
    setReview(null);
    setAuto({
      kind: "rooms", runId: run.id, rooms, excluded: rooms.map(() => false),
      classId: active?.kind === "area" ? active.id : classes.find((c) => c.kind === "area")?.id || null,
      notes: run.result?.notes,
    });
  }
  function showDoors(run: DetectRun) {
    const doors = run.result?.doors;
    if (!openable(run, "Doors", doors) || !doors) return;
    const assign: Record<number, string | null> = {};
    for (const d of doors) if (!(d.width_in in assign)) assign[d.width_in] = d.classification_id;
    setReview(null);
    setAuto({ kind: "doors", runId: run.id, doors, excluded: doors.map(() => false), assign, notes: run.result?.notes });
  }
  function showWalls(run: DetectRun) {
    const walls = run.result?.walls;
    if (!openable(run, "Walls", walls) || !walls || !run.result) return;
    const rejected = run.result.rejected || [];
    setAuto(null);
    setReview({
      runId: run.id,
      walls,
      assign: walls.map((w) => w.classification_id),
      excluded: walls.map(() => false),
      defaultId: active?.kind === "linear" ? active.id : null,
      stats: run.result.stats || {},
      notes: run.result.notes,
      rejected,
      restored: rejected.map(() => false),
    });
  }

  // ---------- rooms and doors ----------
  async function detectRooms(rect?: [number, number, number, number]) {
    if (!sheet || detecting) return;
    if (!sheet.pixels_per_foot) {
      setError("Set the scale first.");
      return;
    }
    setDetecting(true);
    setError("");
    try {
      showRooms(await api<DetectRun>(`/sheets/${sheet.id}/detect-rooms`, { body: rect ? { rect } : {} }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDetecting(false);
    }
  }

  async function detectDoors(rect?: [number, number, number, number]) {
    if (!sheet || detecting) return;
    if (!sheet.pixels_per_foot) {
      setError("Set the scale first.");
      return;
    }
    setDetecting(true);
    setError("");
    try {
      showDoors(await api<DetectRun>(`/sheets/${sheet.id}/detect-doors`, { body: rect ? { rect } : {} }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDetecting(false);
    }
  }

  async function acceptAuto() {
    if (!auto) return;
    setDetecting(true);
    try {
      let created: TakeoffItem[];
      if (auto.kind === "rooms") {
        const rooms = auto.rooms.map((r, index) => ({ index, points: r.points, classification_id: auto.classId }))
          .filter((r) => !auto.excluded[r.index]);
        created = await api<TakeoffItem[]>(`/ai/runs/${auto.runId}/apply-rooms`, { body: { rooms } });
      } else {
        const doors = auto.doors.map((d, index) => ({ index, classification_id: auto.assign[d.width_in] }))
          .filter((d) => !auto.excluded[d.index]);
        created = await api<TakeoffItem[]>(`/ai/runs/${auto.runId}/apply-doors`, { body: { doors } });
      }
      setItems((xs) => [...xs, ...created]);
      recordCreate(auto.kind, created);
      settle(auto.runId);
      setAuto(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDetecting(false);
    }
  }

  async function createDoorType(widthIn: number) {
    if (!auto || auto.kind !== "doors") return;
    try {
      const c = await api<Classification>(`/projects/${projectId}/classifications`, {
        body: { name: `Door ${ftIn(widthIn)} x 7'-0"`, kind: "count", color: "#0891b2",
                opening_width_ft: widthIn / 12, opening_height_ft: 7 },
      });
      setClasses((cs) => [...cs, c]);
      setAuto({ ...auto, assign: { ...auto.assign, [widthIn]: c.id } });
    } catch (e) {
      setError((e as Error).message);
    }
  }

  // AI wall check: poll the run, then fold its decisions into the review.
  const checkId = review?.check && (review.check.status === "queued" || review.check.status === "running")
    ? review.check.runId : null;
  const checkRun = useAiRun(checkId);
  useEffect(() => {
    if (!checkRun || !review?.check || checkRun.id !== review.check.runId) return;
    if (checkRun.status === "queued" || checkRun.status === "running") return;
    if (checkRun.status === "done" && checkRun.result) {
      const r = checkRun.result;
      setReview(applyAiDecisions(
        { ...review, check: { ...review.check, status: "done", providers: r.providers, models: r.models, errors: r.errors,
          traced: r.traces?.length || 0, traceNote: r.trace_note } },
        r.walls,
      ));
    } else {
      setReview({ ...review, check: { ...review.check, status: "failed", error: checkRun.error } });
    }
  }, [checkRun]); // eslint-disable-line react-hooks/exhaustive-deps

  async function checkWalls() {
    if (!review) return;
    try {
      const run = await api<{ id: string; status: "queued" }>(`/ai/runs/${review.runId}/wall-check`, { method: "POST" });
      setReview({ ...review, check: { runId: run.id, status: run.status } });
    } catch (e) {
      setError((e as Error).message);
    }
  }

  useEffect(() => setMarker(null), [selectedId]);

  async function detectWalls(rect?: [number, number, number, number]) {
    if (!sheet || detecting) return;
    if (!sheet.pixels_per_foot) {
      setError("Set the scale first (scale menu or Calibrate). Wall thickness is checked in real inches.");
      return;
    }
    setDetecting(true);
    setError("");
    try {
      showWalls(await api<DetectRun>(`/sheets/${sheet.id}/detect-walls`, { body: rect ? { rect } : {} }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDetecting(false);
    }
  }

  async function acceptWalls() {
    if (!review) return;
    setDetecting(true);
    try {
      // Skipped walls are sent too: they are saved as "not a wall" training labels (Phase 4).
      const walls: { points: Point[]; classification_id: string | null; index?: number; rejected_index?: number }[] = review.walls
        .map((w, index) => ({ points: w.points, classification_id: review.assign[index] || review.defaultId, index }))
        .filter((w) => !review.excluded[w.index] && w.classification_id);
      // Walls the cleanup removed and the reviewer added back: they become normal takeoff items.
      (review.rejected || []).forEach((w, rejected_index) => {
        const classification_id = w.classification_id || review.defaultId;
        if (review.restored?.[rejected_index] && classification_id)
          walls.push({ points: w.points, classification_id, rejected_index });
      });
      const skipped = review.walls.map((_, i) => i).filter((i) => review.excluded[i]);
      const check_run_id = review.check?.status === "done" ? review.check.runId : null;
      const created = await api<TakeoffItem[]>(`/ai/runs/${review.runId}/apply-walls`, { body: { walls, skipped, check_run_id } });
      setItems((xs) => [...xs, ...created]);
      recordCreate("walls", created);
      settle(review.runId);
      setReview(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDetecting(false);
    }
  }

  async function extract(kind: "wall_types" | "door_schedule") {
    if (!region || !sheet) return;
    try {
      const run = await api<{ id: string }>(`/sheets/${sheet.id}/ai/extract`, { body: { kind, rect: region } });
      setAiRunId(run.id);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const imageUrl = useAuthedImage(sheet ? `/sheets/${sheet.id}/image` : null);

  useEffect(() => {
    if (!ready) return;
    Promise.all([
      api<Sheet>(`/sheets/${sheetId}`),
      api<Sheet[]>(`/projects/${projectId}/sheets`),
      api<Classification[]>(`/projects/${projectId}/classifications`),
      api<TakeoffItem[]>(`/sheets/${sheetId}/items`),
      api<DetectRun[]>(`/projects/${projectId}/ai/runs?sheet_id=${sheetId}`),
    ])
      .then(([s, all, cs, its, runs]) => {
        setSheet(s);
        setSheets(all);
        setClasses(cs);
        setItems(its);
        // The newest run of each kind (e.g. from "Find on many sheets" on the project page), offered for
        // review only while nobody has accepted or discarded it. Older runs are superseded either way.
        const newest: Record<string, DetectRun> = {};
        for (const r of runs) if (DETECT_KINDS[r.kind] && !newest[r.kind]) newest[r.kind] = r;
        // Opened from a text search hit: ?at=x,y in sheet pixels.
        const at = new URLSearchParams(window.location.search).get("at")?.split(",").map(Number);
        if (at?.length === 2 && at.every(Number.isFinite)) setMarker([at[0], at[1]]);
        setPending(Object.fromEntries(Object.entries(newest).filter(([, r]) =>
          r.status === "done" && (r.result?.walls || r.result?.rooms || r.result?.doors || []).length)));
      })
      .catch((e) => setError(e.message));
  }, [ready, projectId, sheetId]);

  const active = classes.find((c) => c.id === activeId) || null;

  const chooseTool = useCallback((t: Tool) => {
    setTool(t);
    if (t !== "cutout") setSelectedId(null);
    // Keep the active condition in step with the drawing tool.
    if (isDrawTool(t) && active?.kind !== t) {
      setActiveId(classes.find((c) => c.kind === t)?.id || null);
    }
  }, [active, classes]);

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
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = TOOLS.find((x) => x.key === e.key.toLowerCase());
      if (t) chooseTool(t.id);
      if (e.key.toLowerCase() === "f") setFitSignal((n) => n + 1);
      if (e.key.toLowerCase() === "d" && !review && !auto) detectWalls();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [chooseTool, review, auto, detectWalls]); // eslint-disable-line react-hooks/exhaustive-deps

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

  async function updateScale(pixels_per_foot: number, scale_text: string, scale_source: Sheet["scale_source"]) {
    if (!sheet) return;
    const s = await api<Sheet>(`/sheets/${sheet.id}`, {
      method: "PATCH",
      body: { pixels_per_foot, scale_text, scale_source },
    });
    setSheet(s);
    setItems(await api<TakeoffItem[]>(`/sheets/${sheet.id}/items`)); // quantities were recalculated
  }

  async function calibrate(pixelLength: number) {
    const answer = prompt("What is the real length of the line you drew?\nExamples: 10'  or  12'6\"  or  24.5");
    if (answer === null) return;
    const feet = parseFeet(answer);
    if (!feet) {
      setError(`Could not read "${answer}" as a length.`);
      return;
    }
    await updateScale(pixelLength / feet, `Calibrated (${answer.trim()})`, "calibrated");
    setTool("pan");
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
  const autoBusy = detecting || !!review || !!auto;
  const toolBtn = (t: (typeof TOOLS)[number]) => (
    <button key={t.id} className={`tool ${tool === t.id ? "on" : ""}`} onClick={() => chooseTool(t.id)}
      title={`${t.hint} (${t.key.toUpperCase()})`} aria-pressed={tool === t.id}>
      <Icon name={t.icon} size={18} />{t.label}
    </button>
  );
  const scaleNote = !sheet?.pixels_per_foot ? "No scale set"
    : sheet.scale_source === "detected" ? "read from sheet, check it" : sheet.scale_source === "ai" ? "read by AI"
    : sheet.scale_source === "calibrated" ? "calibrated" : "picked";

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
          <select aria-label="Scale" value={presetValue} style={{ marginLeft: 4, width: 132 }}
            onChange={(e) => {
              const p = SCALE_PRESETS.find((x) => x.label === e.target.value);
              if (p && sheet) updateScale(sheet.dpi * p.inchesPerFoot, p.label, "preset");
            }}>
            <option value="">{sheet?.pixels_per_foot ? sheet.scale_text || "Custom" : "Set scale..."}</option>
            {SCALE_PRESETS.map((p) => <option key={p.label} value={p.label}>{p.label}</option>)}
          </select>
        </div>
        <div className="tgroup">
          <button className={`tool ${review ? "on" : detecting ? "busy" : ""}`} disabled={autoBusy} onClick={() => detectWalls()}
            title="Find walls: vector lines, or the image on scanned sheets (D). Box an area with Area pick first to limit it.">
            <Icon name="walls" size={18} />Walls
          </button>
          <button className={`tool ${auto?.kind === "rooms" ? "on" : ""}`} disabled={autoBusy} onClick={() => detectRooms()}
            title="Find rooms (ceiling areas) enclosed by walls">
            <Icon name="rooms" size={18} />Rooms
          </button>
          <button className={`tool ${auto?.kind === "doors" ? "on" : ""}`} disabled={autoBusy} onClick={() => detectDoors()}
            title="Count doors by their swing arcs (vector PDFs)">
            <Icon name="doors" size={18} />Doors
          </button>
          {TOOLS.filter((t) => t.group === "auto").map(toolBtn)}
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
        {detecting && <span className="small muted" role="status" style={{ paddingRight: 8 }}>Working...</span>}
      </div>

      <div className="viewer-body">
        <nav className="strip" aria-label="Sheets">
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
            onSelect={(id) => { setSelectedId(id); if (id) setSideTab("items"); }}
            onCreate={createItem}
            onDelete={deleteItem}
            onCalibrate={calibrate}
            onRegion={setRegion}
            region={region}
            fitSignal={fitSignal}
            detected={review?.walls.map((w, i) => {
              const flag = review.ai?.[i]?.verdict === "review";
              return {
                points: w.points,
                excluded: review.excluded[i],
                color: classes.find((c) => c.id === (review.assign[i] || review.defaultId))?.color || "#6b7280",
                flag: flag || (!!review.showStyle && wallStyle(w) === review.showStyle),
                label: flag ? `#${i}` : undefined,
              };
            }).concat((review.rejected || []).map((w, i) => ({
              // Removed by cleanup: grey until the reviewer adds it back (click on the drawing or in the list).
              points: w.points,
              excluded: !review.restored?.[i],
              color: classes.find((c) => c.id === (w.classification_id || review.defaultId))?.color || "#6b7280",
              flag: false,
              label: undefined,
            })))}
            marker={marker}
            onUpdate={updateItem}
            onCutout={cutout}
            detectedRooms={auto?.kind === "rooms" ? auto.rooms.map((r, i) => ({
              points: r.points, excluded: auto.excluded[i], label: `${r.name || `Room ${i + 1}`}  ${Math.round(r.area_sqft)} sf`,
              color: classes.find((c) => c.id === auto.classId)?.color || "#16a34a",
            })) : undefined}
            onToggleRoom={(i) => auto?.kind === "rooms" && setAuto({ ...auto, excluded: auto.excluded.map((x, j) => (j === i ? !x : x)) })}
            detectedDoors={auto?.kind === "doors" ? auto.doors.map((d, i) => ({
              point: d.at, excluded: auto.excluded[i], label: ftIn(d.width_in),
              color: classes.find((c) => c.id === auto.assign[d.width_in])?.color || "#0891b2",
            })) : undefined}
            onToggleDoor={(i) => auto?.kind === "doors" && setAuto({ ...auto, excluded: auto.excluded.map((x, j) => (j === i ? !x : x)) })}
            onToggleDetected={(i) => review && setReview(i < review.walls.length
              ? { ...review, excluded: review.excluded.map((x, j) => (j === i ? !x : x)) }
              : { ...review, restored: (review.rejected || []).map((_, j) => (j === i - review.walls.length) !== !!review.restored?.[j]) })}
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

        {region && !aiRunId && (
          <div className="popover" style={{ right: 354 }}>
            <strong>Picked area</strong>
            <span className="xs muted">Run a tool on this area only.</span>
            <button className="primary" disabled={detecting} onClick={() => detectWalls(region)}><Icon name="walls" size={15} />Find walls here</button>
            <button disabled={detecting} onClick={() => detectRooms(region)}><Icon name="rooms" size={15} />Find rooms here</button>
            <button disabled={detecting} onClick={() => detectDoors(region)}><Icon name="doors" size={15} />Count doors here</button>
            <span className="xs muted" style={{ marginTop: 6 }}>Read with AI</span>
            {aiStatus && !aiStatus.enabled ? (
              <span className="xs" style={{ color: "var(--warn)" }}>AI is off. Add ANTHROPIC_API_KEY to .env and restart.</span>
            ) : (
              <>
                <button onClick={() => extract("wall_types")}><Icon name="ai" size={15} />Wall type legend</button>
                <button onClick={() => extract("door_schedule")}><Icon name="ai" size={15} />Door schedule</button>
              </>
            )}
            <button className="ghost" onClick={() => setRegion(null)}>Cancel</button>
          </div>
        )}
        {aiRunId && (
          <AiExtractModal
            runId={aiRunId}
            classifications={classes}
            onClose={() => { setAiRunId(null); setRegion(null); }}
            onCreated={(created) => {
              setClasses((cs) => [...cs, ...created]);
              setAiRunId(null);
              setRegion(null);
              setTool("pan");
            }}
          />
        )}

        <aside className="side" aria-label="Inspector">
          {auto ? (
            <div className="side-body">
              <AutoReview state={auto} classes={classes} busy={detecting} onChange={setAuto}
                onAccept={acceptAuto} onDiscard={() => { discardRun(auto.runId); setAuto(null); }} onCreateDoorType={createDoorType} />
            </div>
          ) : review ? (
            <div className="side-body">
              <WallReview state={review} classes={classes} busy={detecting} onChange={setReview}
                aiProviders={aiStatus?.wall_check || []} onCheck={checkWalls}
                onAccept={acceptWalls} onDiscard={() => { discardRun(review.runId); setReview(null); }} />
            </div>
          ) : (<>
            {Object.keys(pending).length > 0 && (
              <div className="card" style={{ margin: 10, padding: 10 }} role="status">
                <strong className="small">Found on this sheet, not reviewed yet</strong>
                <div className="row small" style={{ flexWrap: "wrap", gap: 6, marginTop: 6 }}>
                  {Object.values(pending).map((r) => {
                    const n = (r.result?.walls || r.result?.rooms || r.result?.doors || []).length;
                    const open = r.kind === "wall_detect" ? showWalls : r.kind === "room_detect" ? showRooms : showDoors;
                    return <button key={r.id} onClick={() => open(r)}>Review {n} {DETECT_KINDS[r.kind]}</button>;
                  })}
                </div>
              </div>
            )}
            <div className="side-tabs" role="tablist">
              <button role="tab" aria-selected={sideTab === "conditions"} className={sideTab === "conditions" ? "active" : ""} onClick={() => setSideTab("conditions")}>Conditions</button>
              <button role="tab" aria-selected={sideTab === "items"} className={sideTab === "items" ? "active" : ""} onClick={() => setSideTab("items")}>
                On this sheet <span className="xs faint">{items.length}</span>
              </button>
            </div>
            <div className="side-body">
              {sideTab === "conditions" ? (<>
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
                    <p style={{ margin: 0 }}>Nothing measured on this sheet yet. Run <b>Walls</b> or pick a condition and draw.</p>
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
          </>)}
        </aside>
      </div>

      <footer className="statusbar" aria-live="polite">
        <span>Scale <b>{sheet?.pixels_per_foot ? sheet.scale_text || "Custom" : "not set"}</b>
          {sheet && <span className={sheet.pixels_per_foot ? "" : "warn"}> {sheet.pixels_per_foot ? `(${scaleNote})` : ""}</span>}</span>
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
