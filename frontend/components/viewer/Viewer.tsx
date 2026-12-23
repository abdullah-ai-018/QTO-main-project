"use client";

import type Konva from "konva";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Circle, Group, Image as KImage, Label, Layer, Line, Rect, Shape, Stage, Tag, Text } from "react-konva";
import PlanLoading from "@/components/viewer/PlanLoading";
import { dist, formatQty, offsetPolyline, polygonArea, polylineLength, SIDE_COLORS } from "@/lib/geometry";
import { floodRoom } from "@/lib/floorfill";
import { keysBelongToPopup } from "@/lib/keyboard";
import type { Classification, Point, SheetMarkup, TakeoffItem } from "@/lib/types";

/** segment: lines that are measured but are not walls. pen, highlight, note: markups on the plan (no quantity). */
export type Tool = "select" | "pan" | "zoom" | "linear" | "area" | "rect" | "count" | "calibrate" | "cutout" | "fill" | "measure" | "angle"
  | "segment" | "pen" | "highlight" | "note";

/** The markup kinds the markup tools make. */
export type MarkupKind = "pen" | "highlight" | "note";

export const SEGMENT_COLOR = "#f97316";

export interface WallOverlay {
  id: string;
  tag: string | null;
  color: string | null;
  box?: [number, number, number, number] | null;
  kind?: string;
  detection: Point[][];
  boundaries: Point[][];
  flagged: boolean;
  removed: boolean;
}

export const DETECTION_COLOR = "#00b333";

const SNAP_PX = 10; // screen pixels
const MIN_SCALE = 0.02;
const MAX_SCALE = 20;

/** The two faces of the selected wall, drawn beside it so the estimator can pick which side a material goes on. */
export interface SideLines {
  itemId: string;
  active: 0 | 1;
  onPick: (side: 0 | 1) => void;
}

interface Props {
  sideLines?: SideLines | null;
  /** Right-click on a traced wall (Select tool): where to show its menu. The page also selects the wall; onSelect is
   *  not called, so a right-click never does what a left click does. */
  onWallMenu?: (id: string, x: number, y: number, at: Point) => void;
  /** Right-click on empty sheet: where to show the menu and the point in sheet pixels. */
  onStageMenu?: (x: number, y: number, at: Point) => void;
  /** Fill floor found the outline of a room. */
  onFloor?: (points: Point[]) => void;
  /** A short message for the estimator (for example: the room is not closed). */
  onNotice?: (message: string) => void;
  /** Fill the room around this point (from the right-click menu). */
  /** near: the point is on a wall or a line, so try just beside it. */
  fillAt?: { n: number; at: Point; near?: boolean } | null;
  /** Zoom buttons and menu: each change of n zooms by factor around the middle of the sheet. */
  zoomSignal?: { n: number; factor?: number; to?: number } | null;
  /** The pointer on the sheet (image pixels), or null when it leaves. */
  onCursor?: (p: Point | null) => void;
  /** The zoom of the sheet (1 = one image pixel per screen pixel), each time it changes. */
  onZoom?: (scale: number) => void;
  imageUrl: string | null;
  /** Fit to this box (x0, y0, x1, y1 in image pixels) instead of the whole sheet: the plan alone in the clean view. */
  fitBox?: [number, number, number, number] | null;
  /** The plan image could not be fetched. */
  imageFailed?: boolean;
  width: number;
  height: number;
  ppf: number | null;
  items: TakeoffItem[];
  /** Ids of walls to mark with a red double-sided signal. */
  doubleFlags?: Set<string>;
  classifications: Classification[];
  active: Classification | null;
  tool: Tool;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onCreate: (points: Point[]) => void;
  onDelete: (id: string) => void;
  onCalibrate: (pixelLength: number) => void;
  fitSignal: number;
  /** Straight-line lock from the tool bar: every new segment is horizontal or vertical, as if Shift were held. */
  ortho?: boolean;
  /** Snap to the corners of what is already drawn (on unless the tool bar turns it off). */
  snapPoints?: boolean;
  /** Show a grid on the sheet: every 5 ft when the scale is known, else every 100 pixels. */
  grid?: boolean;
  /** Snap new points to that grid. */
  snapGrid?: boolean;
  wallOverlays: WallOverlay[];
  showDetections: boolean;
  showAnnotations: boolean;
  selectedWallId: string | null;
  selectWall?: (id: string | null) => void;
  /** A point to highlight, e.g. where a wall's tag was found (proof). */
  marker?: Point | null;
  /** Select tool: drag corners, drag a mid-point to add a corner, Alt+click a corner to remove it. */
  onUpdate?: (id: string, patch: { points?: Point[]; holes?: Point[][] }) => void;
  /** Show a small dot on every corner of every line and area, not only the selected one. */
  cornerDots?: boolean;
  /** Cutout tool: a polygon to cut out of the selected area. */
  onCutout?: (points: Point[]) => void;
  /** Markups on the plan, and the one selected (Select tool). */
  markups?: SheetMarkup[];
  selectedMarkupId?: string | null;
  onMarkupSelect?: (id: string) => void;
  /** A markup is drawn: its kind and its points in sheet pixels. */
  onMarkup?: (kind: MarkupKind, points: Point[]) => void;
  onDeleteMarkup?: (id: string) => void;
  /** Colour for new markups (pen, highlight, note). */
  markColor?: string;
  /** Another plan drawn under this one, from its top left corner, at its own size, with its strength (0 to 1). */
  overlay?: { url: string; width: number; height: number; opacity: number } | null;
  /** A trade's own words for the line of help under the plan, before the first click of a tool. */
  hints?: Partial<Record<Tool, string>>;
}

/** Outer ring + holes in one path. Holes are wound the other way so the non-zero fill leaves them empty. */
function ringPath(ctx: { moveTo: (x: number, y: number) => void; lineTo: (x: number, y: number) => void; closePath: () => void },
  ring: Point[], reverse: boolean) {
  const pts = reverse ? [...ring].reverse() : ring;
  pts.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
  ctx.closePath();
}
const signedArea = (pts: Point[]) => pts.reduce((s, p, i) => {
  const q = pts[(i + 1) % pts.length];
  return s + p[0] * q[1] - q[0] * p[1];
}, 0);

function isTyping() {
  const el = document.activeElement;
  return !!el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT");
}

/** A left click, or a finger tap. A touch event has no button, so it counts as the left one. */
type Press = Konva.KonvaEventObject<MouseEvent | TouchEvent>;
const isLeft = (evt: MouseEvent | TouchEvent) => !("button" in evt) || evt.button === 0;

/** The angle at b between the lines to a and to c, in degrees. */
const degrees = (a: Point, b: Point, c: Point) => {
  const v1 = [a[0] - b[0], a[1] - b[1]], v2 = [c[0] - b[0], c[1] - b[1]];
  const cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (Math.hypot(v1[0], v1[1]) * Math.hypot(v2[0], v2[1]) || 1);
  return (Math.acos(Math.max(-1, Math.min(1, cos))) * 180) / Math.PI;
};

const TAP_SLOP_PX = 12; // a finger that moved further than this was scrolling, not tapping
const LONG_PRESS_MS = 700; // held longer than this it is a long press (the menu), not a tap

export default function Viewer(props: Props) {
  const { imageUrl, width, height, ppf, items, classifications, active, tool, selectedId } = props;
  const wrapRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 800, h: 600 });
  const [img, setImg] = useState<HTMLImageElement | null>(null);
  const [imgBroken, setImgBroken] = useState(false);
  const [view, setView] = useState({ scale: 1, x: 0, y: 0 });
  const middlePan = useRef<{ clientX: number; clientY: number } | null>(null);
  const [draft, setDraft] = useState<Point[]>([]);
  const [cursor, setCursor] = useState<Point | null>(null);
  const [shift, setShift] = useState(false);
  const [space, setSpace] = useState(false);
  const [ruler, setRuler] = useState<[Point, Point] | null>(null); // the Measure tool's last distance
  const [angle, setAngle] = useState<[Point, Point, Point] | null>(null); // the Angle tool's last reading

  const classMap = useMemo(() => new Map(classifications.map((c) => [c.id, c])), [classifications]);
  // Live corner drag: the item's points while dragging; saved on drop.
  const [edit, setEdit] = useState<{ id: string; points: Point[]; index: number } | null>(null);
  const editRef = useRef(edit);
  editRef.current = edit;
  const commitEdit = () => {
    const ed = editRef.current;
    if (ed && props.onUpdate) props.onUpdate(ed.id, { points: ed.points });
    setEdit(null);
  };

  // Keep the stage the size of its container.
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setSize({ w: Math.max(2, el.clientWidth), h: Math.max(2, el.clientHeight) }));
    ro.observe(el);
    setSize({ w: Math.max(2, el.clientWidth), h: Math.max(2, el.clientHeight) });
    return () => ro.disconnect();
  }, []);

  // Hold the middle mouse button and move anywhere on the plan to pan, regardless of the active drawing tool.
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const start = (event: MouseEvent) => {
      if (event.button !== 1) return;
      event.preventDefault();
      middlePan.current = { clientX: event.clientX, clientY: event.clientY };
    };
    const move = (event: MouseEvent) => {
      const origin = middlePan.current;
      if (!origin) return;
      if (!(event.buttons & 4)) { middlePan.current = null; return; }
      event.preventDefault();
      const dx = event.clientX - origin.clientX, dy = event.clientY - origin.clientY;
      middlePan.current = { clientX: event.clientX, clientY: event.clientY };
      setView((view) => ({ ...view, x: view.x + dx, y: view.y + dy }));
    };
    const finish = (event: MouseEvent) => {
      if (event.button === 1) middlePan.current = null;
    };
    const cancel = () => { middlePan.current = null; };
    el.addEventListener("mousedown", start);
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", finish);
    window.addEventListener("blur", cancel);
    return () => {
      el.removeEventListener("mousedown", start);
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", finish);
      window.removeEventListener("blur", cancel);
    };
  }, []);

  useEffect(() => {
    if (!imageUrl) return;
    const i = new window.Image();
    setImgBroken(false);
    i.onload = () => setImg(i);
    i.onerror = () => setImgBroken(true);
    i.src = imageUrl;
    return () => { i.onload = null; i.onerror = null; };
  }, [imageUrl]);

  const [overlayImg, setOverlayImg] = useState<HTMLImageElement | null>(null);
  const overlayUrl = props.overlay?.url;
  useEffect(() => {
    if (!overlayUrl) { setOverlayImg(null); return; }
    const i = new window.Image();
    i.onload = () => setOverlayImg(i);
    i.src = overlayUrl;
    return () => { i.onload = null; };
  }, [overlayUrl]);

  const fit = useCallback(() => {
    if (!width || !height || !size.w) return;
    const [bx0, by0, bx1, by1] = props.fitBox || [0, 0, width, height];
    const bw = Math.max(1, bx1 - bx0), bh = Math.max(1, by1 - by0);
    const s = Math.min(size.w / bw, size.h / bh) * 0.96;
    setView({ scale: s, x: (size.w - bw * s) / 2 - bx0 * s, y: (size.h - bh * s) / 2 - by0 * s });
  }, [width, height, size.w, size.h, props.fitBox]);

  // Fit once when the image first appears, and whenever the parent asks.
  const fitted = useRef(false);
  useEffect(() => {
    if (img && !fitted.current && size.w > 100 && size.h > 100) {
      fit();
      fitted.current = true;
    }
  }, [img, fit, size.w]);
  useEffect(() => {
    if (props.fitSignal) fit();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.fitSignal]);
  // Bring a marked point (search hit, tag) into the middle of the screen, close enough to read.
  useEffect(() => {
    if (!props.marker || !img || !width || !size.w) return;
    const s = Math.max(view.scale, Math.min(size.w / width, size.h / height) * 4);
    setView({ scale: s, x: size.w / 2 - props.marker[0] * s, y: size.h / 2 - props.marker[1] * s });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.marker, img, size.w]);

  // Drop the unfinished shape when the tool changes.
  useEffect(() => { setDraft([]); setRuler(null); setAngle(null); }, [tool, active?.id]);

  const drawing = tool === "linear" || tool === "area" || tool === "rect" || tool === "calibrate" || tool === "cutout" || tool === "measure" || tool === "angle"
    || tool === "segment" || tool === "pen" || tool === "highlight";
  const polyTool = tool === "area" || tool === "cutout";
  const lineTool = tool === "linear" || tool === "segment" || tool === "pen"; // a polyline, finished by double-click or Enter

  // Read the latest draft even from handlers created before the last render.
  const draftRef = useRef<Point[]>([]);
  draftRef.current = draft;
  const lastClick = useRef({ t: 0, x: 0, y: 0 });

  // Where and when the finger went down. Konva reports a tap for any touch that ends on the shape it began on, even
  // after a swipe or a two-finger gesture, so those are told apart here.
  const touch = useRef<{ t: number; x: number; y: number; many: boolean } | null>(null);
  const onTouchStart = (e: Konva.KonvaEventObject<TouchEvent>) => {
    const first = e.evt.touches[0];
    if (first) touch.current = { t: Date.now(), x: first.clientX, y: first.clientY, many: e.evt.touches.length > 1 };
  };
  /** The tap handler that does what a left click does. */
  const tap = (run: (e: Press) => void) => (e: Konva.KonvaEventObject<Event>) => {
    const evt = e.evt as TouchEvent;
    // Without this the browser follows a tap with a mouse click of its own, and the same action would run twice.
    if (evt.cancelable) evt.preventDefault();
    const from = touch.current;
    const to = evt.changedTouches?.[0];
    if (!from || !to || from.many || Date.now() - from.t > LONG_PRESS_MS
      || Math.hypot(to.clientX - from.x, to.clientY - from.y) > TAP_SLOP_PX) return;
    run(e as Press);
  };

  const finish = useCallback(() => {
    const d = draftRef.current;
    const pts = d.filter((p, i) => i === 0 || dist(p, d[i - 1]) > 0.5);
    if (tool === "linear" && pts.length >= 2) props.onCreate(pts);
    if (tool === "segment" && pts.length >= 2) props.onCreate(pts);
    if (tool === "pen" && pts.length >= 2) props.onMarkup?.("pen", pts);
    if (tool === "area" && pts.length >= 3) props.onCreate(pts);
    if (tool === "cutout" && pts.length >= 3) props.onCutout?.(pts);
    draftRef.current = [];
    setDraft([]);
  }, [tool, props]);

  // Keyboard: Enter finish, Esc cancel, Backspace undo point / delete selection, Shift ortho, Space pan.
  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      // A popup keeps its keys: Delete must not remove the wall behind it, and Space must still press its buttons.
      if (isTyping() || keysBelongToPopup(e)) return;
      if (e.key === "Shift") setShift(true);
      if (e.key === " ") {
        setSpace(true);
        e.preventDefault();
      }
      if (e.key === "Enter") finish();
      if (e.key === "Escape") {
        if (draft.length) setDraft([]);
        else {
          props.onSelect(null);
          props.selectWall?.(null);
        }
      }
      if (e.key === "Backspace" || e.key === "Delete") {
        if (draft.length) setDraft((d) => d.slice(0, -1));
        else if (selectedId) props.onDelete(selectedId);
        else if (props.selectedMarkupId && props.onDeleteMarkup) props.onDeleteMarkup(props.selectedMarkupId);
        e.preventDefault();
      }
    };
    const up = (e: KeyboardEvent) => {
      if (e.key === "Shift") setShift(false);
      if (e.key === " ") setSpace(false);
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
    };
  }, [finish, draft.length, selectedId, props]);

  const vertices = useMemo(() => {
    const v: Point[] = [];
    for (const it of items) if (it.kind !== "count") v.push(...it.points);
    return v;
  }, [items]);

  const gridStep = ppf ? ppf * 5 : 100;
  const toGrid = (pt: Point): Point => [Math.round(pt[0] / gridStep) * gridStep, Math.round(pt[1] / gridStep) * gridStep];
  const gridLines = useMemo(() => {
    if (!props.grid || !width || !height) return [] as number[][];
    const out: number[][] = [];
    for (let x = 0; x <= width; x += gridStep) out.push([x, 0, x, height]);
    for (let y = 0; y <= height; y += gridStep) out.push([0, y, width, y]);
    return out;
  }, [props.grid, width, height, gridStep]);

  /** Pointer position in image pixels, with ortho (Shift) and vertex snapping. */
  const pointerToImage = (stage: Konva.Stage): Point | null => {
    const p = stage.getPointerPosition();
    if (!p) return null;
    let pt: Point = [(p.x - view.x) / view.scale, (p.y - view.y) / view.scale];
    const last = draft[draft.length - 1];
    if ((shift || props.ortho) && last) {
      const dx = Math.abs(pt[0] - last[0]);
      const dy = Math.abs(pt[1] - last[1]);
      pt = dx > dy ? [pt[0], last[1]] : [last[0], pt[1]];
      return pt;
    }
    if (props.snapPoints === false) return props.snapGrid ? toGrid(pt) : pt;
    const snapDist = SNAP_PX / view.scale;
    let best: Point | null = null;
    let bestD = snapDist;
    for (const v of polyTool && draft.length >= 3 ? [draft[0], ...vertices] : vertices) {
      const d = dist(v, pt);
      if (d < bestD) {
        best = v;
        bestD = d;
      }
    }
    if (best) return [best[0], best[1]];
    return props.snapGrid ? toGrid(pt) : pt;
  };

  /** Zoom to an exact scale around the middle of the canvas. */
  const zoomTo = (target: number) => {
    const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, target));
    const cx = size.w / 2, cy = size.h / 2;
    const mx = (cx - view.x) / view.scale, my = (cy - view.y) / view.scale;
    setView({ scale, x: cx - mx * scale, y: cy - my * scale });
  };
  useEffect(() => { props.onZoom?.(view.scale); }, [view.scale]); // eslint-disable-line react-hooks/exhaustive-deps

  /** Zoom around the middle of the canvas (buttons). */
  const zoomBy = (factor: number) => {
    const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, view.scale * factor));
    const cx = size.w / 2, cy = size.h / 2;
    const mx = (cx - view.x) / view.scale, my = (cy - view.y) / view.scale;
    setView({ scale, x: cx - mx * scale, y: cy - my * scale });
  };

  const onWheel = (e: Konva.KonvaEventObject<WheelEvent>) => {
    e.evt.preventDefault();
    const stage = e.target.getStage();
    const p = stage?.getPointerPosition();
    if (!p) return;
    const delta = e.evt.ctrlKey ? e.evt.deltaY * 8 : e.evt.deltaY; // pinch on trackpads sends ctrl+wheel
    const factor = Math.pow(1.0015, -delta);
    const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, view.scale * factor));
    const mx = (p.x - view.x) / view.scale;
    const my = (p.y - view.y) / view.scale;
    setView({ scale, x: p.x - mx * scale, y: p.y - my * scale });
  };

  /** Fill floor: outline the room around a point and hand it to the page, or say why it could not. */
  const fillRoom = (pt: Point, near = false) => {
    if (!img) return;
    const walls = items.filter((i) => i.kind === "linear").map((i) => i.points);
    // On a wall or a plan line the point itself is not inside a room: look a little to each side of it.
    const around: Point[] = near
      ? [pt, ...[14, 28, 48].flatMap((r) => [0, 1, 2, 3, 4, 5, 6, 7].map((k): Point => [pt[0] + r * Math.cos(k * Math.PI / 4), pt[1] + r * Math.sin(k * Math.PI / 4)]))]
      : [pt];
    let last = floodRoom(img, width, height, walls, around[0]);
    for (let i = 1; "error" in last && i < around.length; i++) last = floodRoom(img, width, height, walls, around[i]);
    if ("error" in last) props.onNotice?.(last.error);
    else props.onFloor?.(last.points);
  };
  /** The point of a pointer event in sheet pixels. */
  const sheetPoint = (e: Konva.KonvaEventObject<PointerEvent>): Point => {
    const p = e.target.getStage()?.getPointerPosition();
    return p ? [(p.x - view.x) / view.scale, (p.y - view.y) / view.scale] : [0, 0];
  };
  const fillSeen = useRef(0);
  useEffect(() => {
    if (props.fillAt && props.fillAt.n !== fillSeen.current) {
      fillSeen.current = props.fillAt.n;
      fillRoom(props.fillAt.at, props.fillAt.near);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.fillAt]);
  const zoomSeen = useRef(0);
  useEffect(() => {
    if (props.zoomSignal && props.zoomSignal.n !== zoomSeen.current) {
      zoomSeen.current = props.zoomSignal.n;
      if (props.zoomSignal.to) zoomTo(props.zoomSignal.to);
      else zoomBy(props.zoomSignal.factor || 1);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.zoomSignal]);

  const onStageMenu = (e: Konva.KonvaEventObject<PointerEvent>) => {
    const stage = e.target.getStage();
    if (!stage || e.target !== stage || !props.onStageMenu) return;
    e.evt.preventDefault();
    const p = stage.getPointerPosition();
    if (!p) return;
    props.onStageMenu(e.evt.clientX, e.evt.clientY, [(p.x - view.x) / view.scale, (p.y - view.y) / view.scale]);
  };

  const onClick = (e: Press) => {
    if (!isLeft(e.evt) || space || tool === "pan") return;
    const stage = e.target.getStage();
    if (!stage) return;
    if (tool === "select") {
      if (e.target === stage) {
        props.onSelect(null);
        props.selectWall?.(null);
      }
      return;
    }
    const pt = pointerToImage(stage);
    const screen = stage.getPointerPosition();
    if (!pt || !screen) return;
    if (tool === "zoom") {
      const factor = "altKey" in e.evt && e.evt.altKey ? 1 / 1.6 : 1.6;
      const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, view.scale * factor));
      setView({ scale, x: screen.x - pt[0] * scale, y: screen.y - pt[1] * scale });
      return;
    }
    if (tool === "fill") {
      fillRoom(pt);
      return;
    }
    if (tool === "rect") {
      if (draft.length === 0) setDraft([pt]);
      else {
        const [a] = draft;
        setDraft([]);
        if (Math.abs(pt[0] - a[0]) > 2 && Math.abs(pt[1] - a[1]) > 2) props.onCreate([a, [pt[0], a[1]], pt, [a[0], pt[1]]]);
      }
      return;
    }
    if (tool === "highlight") {
      if (draft.length === 0) setDraft([pt]);
      else {
        const [a] = draft;
        setDraft([]);
        if (Math.abs(pt[0] - a[0]) > 2 && Math.abs(pt[1] - a[1]) > 2) props.onMarkup?.("highlight", [a, pt]);
      }
      return;
    }
    if (tool === "note") {
      props.onMarkup?.("note", [pt]);
      return;
    }
    if (tool === "angle") {
      if (draft.length === 0) setAngle(null);
      if (draft.length < 2) setDraft([...draft, pt]);
      else {
        const [a, b] = draft;
        setDraft([]);
        if (dist(a, b) > 1 && dist(b, pt) > 1) setAngle([a, b, pt]);
      }
      return;
    }
    if (tool === "measure") {
      if (draft.length === 0) { setRuler(null); setDraft([pt]); }
      else {
        const a = draft[0];
        setDraft([]);
        if (dist(a, pt) > 1) setRuler([a, pt]);
      }
      return;
    }

    // Our own double-click: second click within 350 ms on (almost) the same spot finishes the shape.
    const now = Date.now();
    const lc = lastClick.current;
    // A finger does not land twice on the same pixel: a double tap is allowed more room than a double click.
    const isDouble = now - lc.t < 350 && Math.hypot(screen.x - lc.x, screen.y - lc.y) < ("button" in e.evt ? 6 : 24);
    lastClick.current = { t: isDouble ? 0 : now, x: screen.x, y: screen.y };
    if (isDouble && (lineTool || polyTool)) {
      finish();
      return;
    }

    if (tool === "count") {
      props.onCreate([pt]);
      return;
    }
    if (tool === "calibrate") {
      if (draft.length === 0) setDraft([pt]);
      else {
        const d = dist(draft[0], pt);
        setDraft([]);
        if (d > 2) props.onCalibrate(d);
      }
      return;
    }
    if (polyTool && draft.length >= 3 && dist(pt, draft[0]) < 0.01) {
      finish(); // clicked back on the first point: close the polygon
      return;
    }
    setDraft((d) => [...d, pt]);
  };

  const onMouseMove = (e: Konva.KonvaEventObject<MouseEvent>) => {
    const stage = e.target.getStage();
    if (stage && drawing) setCursor(pointerToImage(stage));
    if (stage) props.onCursor?.(pointerToImage(stage));
  };

  const sw = (px: number) => px / view.scale; // constant on-screen stroke width

  // ---------- HUD text ----------
  let hud = "";
  const rectTool = tool === "rect" || tool === "highlight";
  const preview: Point[] = rectTool && cursor && draft.length === 1
    ? [draft[0], [cursor[0], draft[0][1]], cursor, [draft[0][0], cursor[1]]]
    : cursor && draft.length ? [...draft, cursor] : draft;
  if (tool === "calibrate") {
    hud = draft.length ? "Click the second point of a known length" : "Calibrate: click the first point of a known length (e.g. a dimension line)";
  } else if (tool === "linear") {
    hud = draft.length
      ? `Length: ${ppf ? formatQty("linear", polylineLength(preview) / ppf) : "set scale first"}  ·  Double-click or Enter to finish · Shift = straight`
      : "Click to start a wall run";
  } else if (tool === "segment") {
    hud = draft.length
      ? `Segment: ${ppf ? formatQty("linear", polylineLength(preview) / ppf) : "set scale first"}  ·  Double-click or Enter to finish · Shift = straight`
      : "Segment: click to start a line you want measured (not a wall)";
  } else if (tool === "pen") {
    hud = draft.length ? "Pen: double-click or Enter to finish the line · Escape cancels" : "Pen markup: click the points of a line to draw on the plan";
  } else if (tool === "highlight") {
    hud = draft.length ? "Highlight: click the opposite corner" : "Highlight: click one corner, then the opposite corner";
  } else if (tool === "note") {
    hud = "Note: click where the note should go, then type it";
  } else if (tool === "area") {
    hud = draft.length >= 2
      ? `Area: ${ppf ? formatQty("area", polygonArea(preview) / ppf ** 2) : "set scale first"}  ·  Click first point, double-click or Enter to close`
      : "Click the corners of the ceiling area";
  } else if (tool === "cutout") {
    hud = draft.length >= 2
      ? `Cutout: ${ppf ? formatQty("area", polygonArea(preview) / ppf ** 2) : ""}  ·  Click first point, double-click or Enter to close`
      : "Cutout: click the corners of the part to remove from the selected area (shaft, column, open-to-above)";
  } else if (tool === "rect") {
    hud = draft.length ? `Area: ${ppf && preview.length >= 4 ? formatQty("area", polygonArea(preview) / ppf ** 2) : ""}  ·  Click the opposite corner` : "Rectangle: click one corner, then the opposite corner";
  } else if (tool === "fill") hud = "Fill floor: click inside a room whose walls are closed all round";
  else if (tool === "angle") {
    const pts = draft.length && cursor ? [...draft, cursor] : draft;
    hud = pts.length === 3 ? `Angle: ${degrees(pts[0], pts[1], pts[2]).toFixed(1)}°  ·  Click the end of the second arm`
      : draft.length === 1 ? "Angle: click the corner (the point where the two lines meet)"
      : draft.length === 2 ? "Angle: click the end of the second arm"
      : angle ? `Angle: ${degrees(angle[0], angle[1], angle[2]).toFixed(1)}°  ·  Click to measure another` : "Angle: click the end of the first arm";
  } else if (tool === "measure") {
    hud = draft.length ? `Distance: ${ppf && preview.length >= 2 ? formatQty("linear", dist(preview[0], preview[preview.length - 1]) / ppf) : ""}  ·  Click the second point`
      : ruler && ppf ? `Distance: ${formatQty("linear", dist(ruler[0], ruler[1]) / ppf)}  ·  Click to measure again` : "Measure: click two points to see the distance (nothing is saved)";
  } else if (tool === "zoom") hud = "Click to zoom in · Alt+click to zoom out";
  else if (tool === "count") hud = "Click each item to count it";
  else if (tool === "select") hud = selectedId ? "Drag corners to edit · drag a small dot to add a corner · Alt+click a corner to remove it · Delete removes · Esc deselects · Right-click a wall for double trace" : "Click an item to select it";
  else hud = "Drag to move around · scroll to zoom";
  if (!draft.length && props.hints?.[tool] && !(tool === "select" && !selectedId)) hud = props.hints[tool]!;

  const selected = items.find((i) => i.id === selectedId);
  const cursorStyle = space || tool === "pan" ? "grab" : tool === "select" ? "default" : tool === "zoom" ? "zoom-in" : "crosshair";
  const markTool = tool === "pen" || tool === "highlight" || tool === "note";
  const color = tool === "calibrate" || tool === "measure" || tool === "angle" ? "#ef4444" : tool === "cutout" ? "#111827"
    : markTool ? props.markColor || "#dc2626" : tool === "segment" ? SEGMENT_COLOR : active?.color || "#2563eb";
  const selectOverlay = (id: string) => (e: Press) => {
    if (!props.selectWall || tool !== "select" || space || !isLeft(e.evt)) return;
    e.cancelBubble = true;
    props.selectWall(id);
  };
  /** Right-click (or a long press) on a traced wall, its corner handles or its side lines. */
  const itemMenu = (id: string) => (e: Konva.KonvaEventObject<PointerEvent>) => {
    if (tool !== "select" || !props.onWallMenu) return;
    e.evt.preventDefault();
    e.cancelBubble = true;
    props.onWallMenu(id, e.evt.clientX, e.evt.clientY, sheetPoint(e));
  };

  return (
    <div ref={wrapRef} className="canvas-wrap" style={{ cursor: cursorStyle }}>
      <Stage
        width={size.w}
        height={size.h}
        scaleX={view.scale}
        scaleY={view.scale}
        x={view.x}
        y={view.y}
        draggable={tool === "pan" || space}
        onDragMove={(e) => e.target === e.target.getStage() && setView((v) => ({ ...v, x: e.target.x(), y: e.target.y() }))}
        onDragEnd={(e) => e.target === e.target.getStage() && setView((v) => ({ ...v, x: e.target.x(), y: e.target.y() }))}
        onWheel={onWheel}
        onClick={onClick}
        onTouchStart={onTouchStart}
        onTap={tap(onClick)}
        onContextMenu={onStageMenu}
        onMouseMove={onMouseMove}
        onMouseLeave={() => { setCursor(null); props.onCursor?.(null); }}
      >
        <Layer listening={false}>
          {img && <KImage image={img} width={width} height={height} />}
          {overlayImg && props.overlay && (
            <KImage image={overlayImg} width={props.overlay.width} height={props.overlay.height} opacity={props.overlay.opacity} />
          )}
          {gridLines.map((l, i) => (
            <Line key={i} points={l} stroke="#3b82f6" opacity={0.35} strokeWidth={1 / view.scale} />
          ))}
        </Layer>

        <Layer>
          {items.map((it0) => {
            const it = edit && edit.id === it0.id ? { ...it0, points: edit.points } : it0;
            const c = classMap.get(it.classification_id);
            const col = c?.color || "#888";
            const isSel = it.id === selectedId;
            const select = (e: Press) => {
              // Konva fires click for every button: the right one belongs to the menu only.
              if (tool !== "select" || !isLeft(e.evt)) return; // let drawing tools receive the click
              e.cancelBubble = true;
              props.onSelect(it.id);
            };
            if (it.kind === "count") {
              const [x, y] = it.points[0];
              return (
                <Circle key={it.id} x={x} y={y} radius={sw(isSel ? 10 : 7)} fill={col}
                  stroke={isSel ? "#111" : "#fff"} strokeWidth={sw(2)} onClick={select} onTap={tap(select)}
                  onContextMenu={itemMenu(it.id)} />
              );
            }
            if (it.kind === "area" && it.holes?.length) {
              const outerCw = signedArea(it.points) > 0;
              return (
                <Shape key={it.id} stroke={col} strokeWidth={sw(isSel ? 6 : 4)} opacity={isSel ? 1 : 0.85}
                  fill={`${col}40`} lineJoin="round" hitStrokeWidth={sw(14)} dash={isSel ? [sw(10), sw(6)] : undefined}
                  onClick={select} onTap={tap(select)} onContextMenu={itemMenu(it.id)}
                  sceneFunc={(ctx, shape) => {
                    ctx.beginPath();
                    ringPath(ctx, it.points, false);
                    for (const h of it.holes || []) ringPath(ctx, h, (signedArea(h) > 0) === outerCw);
                    ctx.fillStrokeShape(shape);
                  }} />
              );
            }
            return (
              <Line key={it.id} points={it.points.flat()} closed={it.kind === "area"}
                stroke={col} strokeWidth={sw(isSel ? 6 : 4)} opacity={isSel ? 1 : 0.85}
                fill={it.kind === "area" ? `${col}40` : undefined}
                lineCap="round" lineJoin="round" hitStrokeWidth={sw(14)}
                dash={isSel ? [sw(10), sw(6)] : undefined} onClick={select} onTap={tap(select)}
                onContextMenu={itemMenu(it.id)} />
            );
          })}
          {props.cornerDots && items.map((it) => (it.kind === "count" || it.id === selectedId ? null : (
            <Group key={`c${it.id}`} listening={false}>
              {it.points.map((p, i) => (
                <Circle key={i} x={p[0]} y={p[1]} radius={sw(3.5)} fill="#fff" stroke="#111" strokeWidth={sw(1.5)} />
              ))}
            </Group>
          )))}
          {items.filter((it) => props.doubleFlags?.has(it.id) && it.points.length > 1).map((it) => {
            const k = Math.floor((it.points.length - 1) / 2);
            const a = it.points[k], b = it.points[k + 1];
            const x = (a[0] + b[0]) / 2, y = (a[1] + b[1]) / 2;
            return (
              <Group key={`df${it.id}`} x={x} y={y} listening={false}>
                <Circle radius={sw(11)} fill="#dc2626" stroke="#fff" strokeWidth={sw(2)} />
                <Text x={sw(-11)} y={sw(-7)} width={sw(22)} align="center" text="!" fontSize={sw(15)} fontStyle="bold" fill="#fff" />
                <Text x={sw(16)} y={sw(-8)} text="Double sided" fontSize={sw(13)} fontStyle="bold" fill="#dc2626" />
              </Group>
            );
          })}
        </Layer>

        <Layer listening={tool === "select"}>
          {(props.markups || []).map((m) => (
            <MarkupShape key={m.id} m={m} sw={sw} selected={props.selectedMarkupId === m.id}
              onPick={() => props.onMarkupSelect?.(m.id)} tap={tap} />
          ))}
        </Layer>

        {tool === "select" && selected && selected.kind !== "count" && props.onUpdate && (
          <Layer>
            {(() => {
              const pts = edit && edit.id === selected.id ? edit.points : selected.points;
              const closed = selected.kind === "area";
              const mids: { at: Point; after: number }[] = [];
              for (let i = 0; i < pts.length - (closed ? 0 : 1); i++) {
                const a = pts[i], b = pts[(i + 1) % pts.length];
                mids.push({ at: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], after: i });
              }
              const minPts = closed ? 3 : 2;
              return (
                <>
                  {mids.map((m, k) => (
                    <Circle key={`m${k}`} x={m.at[0]} y={m.at[1]} radius={sw(4)} fill="#fff" stroke="#6b7280"
                      strokeWidth={sw(1.5)} draggable onContextMenu={itemMenu(selected.id)}
                      onDragStart={() => {
                        const next = [...pts];
                        next.splice(m.after + 1, 0, m.at);
                        setEdit({ id: selected.id, points: next, index: m.after + 1 });
                      }}
                      onDragMove={(e) => setEdit((ed) => ed && ({
                        ...ed, points: ed.points.map((p, j) => (j === ed.index ? [e.target.x(), e.target.y()] as Point : p)),
                      }))}
                      onDragEnd={() => commitEdit()} />
                  ))}
                  {pts.map((p, i) => (
                    <Circle key={`v${i}`} x={p[0]} y={p[1]} radius={sw(6)} fill="#fff" stroke="#111"
                      strokeWidth={sw(2)} draggable onContextMenu={itemMenu(selected.id)}
                      onClick={(e) => {
                        e.cancelBubble = true;
                        if (e.evt.button === 0 && e.evt.altKey && pts.length > minPts) {
                          props.onUpdate!(selected.id, { points: pts.filter((_, j) => j !== i) });
                        }
                      }}
                      onDragStart={() => setEdit({ id: selected.id, points: pts, index: i })}
                      onDragMove={(e) => setEdit((ed) => ed && ({
                        ...ed, points: ed.points.map((q, j) => (j === i ? [e.target.x(), e.target.y()] as Point : q)),
                      }))}
                      onDragEnd={() => commitEdit()} />
                  ))}
                </>
              );
            })()}
          </Layer>
        )}

        {props.sideLines && (() => {
          const wall = items.find((i) => i.id === props.sideLines!.itemId);
          if (!wall || wall.kind !== "linear" || wall.points.length < 2) return null;
          const gap = sw(11);
          const faces = [offsetPolyline(wall.points, gap), offsetPolyline(wall.points, -gap)];
          return (
            <Layer>
              {faces.map((face, side) => {
                const on = props.sideLines!.active === side;
                const mid = face[Math.floor((face.length - 1) / 2)];
                const next = face[Math.floor((face.length - 1) / 2) + 1] || mid;
                const at: Point = [(mid[0] + next[0]) / 2, (mid[1] + next[1]) / 2];
                const pick = (e: Press) => {
                  if (!isLeft(e.evt)) return;
                  e.cancelBubble = true;
                  props.sideLines!.onPick(side as 0 | 1);
                };
                return (
                  <Group key={side}>
                    <Line points={face.flat()} stroke={SIDE_COLORS[side]} strokeWidth={sw(on ? 5 : 3)} opacity={on ? 1 : 0.7}
                      dash={on ? undefined : [sw(8), sw(5)]} lineCap="round" lineJoin="round" hitStrokeWidth={sw(16)}
                      onClick={pick} onTap={tap(pick)} onContextMenu={itemMenu(wall.id)} />
                    <Circle x={at[0]} y={at[1]} radius={sw(9)} fill={SIDE_COLORS[side]} stroke="#fff" strokeWidth={sw(2)}
                      onClick={pick} onTap={tap(pick)} onContextMenu={itemMenu(wall.id)} />
                    <Text x={at[0] - sw(9)} y={at[1] - sw(6)} width={sw(18)} align="center" text={side === 0 ? "A" : "B"}
                      fontSize={sw(12)} fontStyle="bold" fill="#fff" listening={false} />
                  </Group>
                );
              })}
            </Layer>
          );
        })()}

        {props.showDetections && props.wallOverlays.length > 0 && (
          <Layer listening={!!props.selectWall && tool === "select"}>
            {props.wallOverlays.map((wall) => {
              const box = wall.box;
              const selected = props.selectedWallId === wall.id;
              const opacity = wall.removed && !selected ? 0.45 : 0.95;
              return (
                <Group key={wall.id} opacity={opacity} onClick={selectOverlay(wall.id)} onTap={tap(selectOverlay(wall.id))}>
                  {wall.detection.map((path, index) => (
                    <Line key={index} points={path.flat()} stroke={DETECTION_COLOR} strokeWidth={sw(selected ? 6 : 4)}
                      hitStrokeWidth={sw(14)} lineCap="round" lineJoin="round" />
                  ))}
                  {!wall.detection.length && box && wall.kind === "tag_callout" && (() => {
                    const pad = sw(3);
                    const x = box[0] - pad, y = box[1] - pad;
                    const w = box[2] - box[0] + pad * 2, h = box[3] - box[1] + pad * 2;
                    const m = sw(selected ? 20 : 17); // dark-green marker, attached at the box's top-right corner
                    const mx = x + w - m * 0.35, my = y - m * 0.65;
                    return (
                      <>
                        <Rect x={x} y={y} width={w} height={h} cornerRadius={sw(2)}
                          fill="#86efac33" stroke="#4ade80" strokeWidth={sw(selected ? 3 : 2)} hitStrokeWidth={sw(10)} />
                        <Rect x={mx} y={my} width={m} height={m} cornerRadius={sw(3)}
                          fill={DETECTION_COLOR} stroke="#14532d" strokeWidth={sw(1.5)} />
                        {/* tag glyph: rotated label shape with a punched hole */}
                        <Line points={[mx + m * 0.22, my + m * 0.42, mx + m * 0.5, my + m * 0.14, mx + m * 0.82, my + m * 0.14,
                          mx + m * 0.82, my + m * 0.46, mx + m * 0.54, my + m * 0.78]} closed fill="#ffffff"
                          stroke="#ffffff" strokeWidth={sw(0.5)} lineJoin="round" />
                        <Circle x={mx + m * 0.66} y={my + m * 0.3} radius={m * 0.07} fill={DETECTION_COLOR} />
                      </>
                    );
                  })()}
                  {!wall.detection.length && box && wall.kind !== "tag_callout" && (
                    <Circle x={(box[0] + box[2]) / 2} y={(box[1] + box[3]) / 2}
                      radius={sw(selected ? 9 : 6)} fill={DETECTION_COLOR}
                      stroke="#ffffff" strokeWidth={sw(2)} hitStrokeWidth={sw(16)} />
                  )}
                </Group>
              );
            })}
          </Layer>
        )}

        {props.showAnnotations && props.wallOverlays.some((wall) => wall.boundaries.length > 0 && !wall.removed) && (
          <Layer listening={!!props.selectWall && tool === "select"}>
            {props.wallOverlays.filter((wall) => !wall.removed && wall.color).map((wall) => (
              <Group key={wall.id} onClick={selectOverlay(wall.id)} onTap={tap(selectOverlay(wall.id))}>
                {wall.boundaries.map((boundary, index) => (
                  <Line key={index} points={boundary.flat()} stroke={wall.color!}
                    strokeWidth={sw(props.selectedWallId === wall.id ? 5 : 3)} hitStrokeWidth={sw(13)}
                    lineCap="round" lineJoin="round" />
                ))}
              </Group>
            ))}
          </Layer>
        )}

        {(props.showDetections || props.showAnnotations) && props.wallOverlays.length > 0 && (
          <Layer listening={false}>
            {props.wallOverlays.map((wall) => {
              const selected = props.selectedWallId === wall.id;
              const canHighlight = props.showDetections || (props.showAnnotations && wall.boundaries.length && !wall.removed);
              if (!canHighlight || (!selected && !(props.selectWall && wall.flagged && !wall.removed))) return null;
              const anchor = props.showAnnotations && !wall.removed ? wall.boundaries[0]?.[0] : null;
              const at = anchor ?? wall.detection[0]?.[0] ?? (wall.box ? [wall.box[0], wall.box[1]] : null);
              if (!at) return null;
              return (
                <Group key={wall.id} x={at[0]} y={at[1]}>
                  <Circle radius={sw(selected ? 7 : 5)} stroke={wall.flagged ? "#8b4a05" : "#164559"}
                    fill={wall.flagged ? "#ffdf87" : "#e5f6fb"} strokeWidth={sw(2)} />
                  {selected && <Text x={sw(11)} y={sw(-9)} text={wall.tag || "Unassigned"} fontSize={sw(14)}
                    fontStyle="bold" fill="#153a49" stroke="#fff" strokeWidth={sw(0.45)} />}
                </Group>
              );
            })}
          </Layer>
        )}

        <Layer listening={false}>
          {props.marker && (
            <Circle x={props.marker[0]} y={props.marker[1]} radius={sw(18)} stroke="#7c3aed" strokeWidth={sw(3)}
              fill="#7c3aed22" />
          )}
          {preview.length > 0 && (
            <Line points={preview.flat()} stroke={color} strokeWidth={sw(3)}
              closed={(polyTool || rectTool) && preview.length >= 3}
              fill={tool === "area" || rectTool ? `${color}30` : tool === "cutout" ? "#ffffffaa" : undefined}
              dash={[sw(8), sw(5)]} lineCap="round" lineJoin="round" />
          )}
          {angle && (
            <Group listening={false}>
              <Line points={[...angle[0], ...angle[1], ...angle[2]]} stroke="#ef4444" strokeWidth={sw(2)} dash={[sw(6), sw(4)]} />
              <Text x={angle[1][0] + sw(10)} y={angle[1][1] - sw(20)} text={`${degrees(angle[0], angle[1], angle[2]).toFixed(1)}°`}
                fontSize={sw(14)} fontStyle="bold" fill="#b91c1c" stroke="#fff" strokeWidth={sw(0.4)} />
            </Group>
          )}
          {ruler && (
            <>
              <Line points={ruler.flat()} stroke="#ef4444" strokeWidth={sw(2)} dash={[sw(6), sw(4)]} />
              {ppf && <Text x={(ruler[0][0] + ruler[1][0]) / 2 + sw(8)} y={(ruler[0][1] + ruler[1][1]) / 2 - sw(18)}
                text={formatQty("linear", dist(ruler[0], ruler[1]) / ppf)} fontSize={sw(14)} fontStyle="bold" fill="#b91c1c" stroke="#fff" strokeWidth={sw(0.4)} />}
            </>
          )}
          {draft.map((p, i) => (
            <Circle key={i} x={p[0]} y={p[1]} radius={sw(i === 0 && polyTool ? 6 : 4)} fill="#fff"
              stroke={color} strokeWidth={sw(2)} />
          ))}
          {selected && selected.quantity !== null && (
            <Text x={selected.points[0][0] + sw(10)} y={selected.points[0][1] - sw(24)}
              text={formatQty(selected.kind, selected.quantity)} fontSize={sw(14)} fill="#111"
              padding={sw(4)} fontStyle="bold" />
          )}
        </Layer>
      </Stage>

      {!img && <PlanLoading failed={props.imageFailed || imgBroken} />}
      {!ppf && tool !== "calibrate" && img && <div className="banner">This sheet has no scale. Pick one from the scale menu or use Calibrate.</div>}
      {(tool === "count" || tool === "area" || tool === "rect") && !active && (
        <div className="banner">Pick a condition on the right first.</div>
      )}
      <div className="hud">{hud}</div>
      {/* Zoom in, zoom out and fit are in the tool sidebar; the sheet only shows how far it is zoomed. */}
    </div>
  );
}

/** One markup on the plan: a pen line, a highlight, a note or a picture. Clicking it selects it (Select tool). */
function MarkupShape({ m, sw, selected, onPick, tap }: {
  m: SheetMarkup; sw: (px: number) => number; selected: boolean; onPick: () => void;
  tap: (run: (e: Press) => void) => (e: Konva.KonvaEventObject<Event>) => void;
}) {
  const pick = (e: Press) => {
    if (!isLeft(e.evt)) return;
    e.cancelBubble = true;
    onPick();
  };
  const xs = m.points.map((p) => p[0]);
  const ys = m.points.map((p) => p[1]);
  const x0 = Math.min(...xs), y0 = Math.min(...ys);
  const box = { x: x0, y: y0, w: Math.max(...xs) - x0, h: Math.max(...ys) - y0 };
  const outline = selected ? (
    <Rect x={box.x - sw(5)} y={box.y - sw(5)} width={box.w + sw(10)} height={box.h + sw(10)} stroke="#2563eb"
      dash={[sw(6), sw(4)]} strokeWidth={sw(1.5)} listening={false} />
  ) : null;
  if (m.kind === "pen") {
    return (
      <Group>
        <Line points={m.points.flat()} stroke={m.color} strokeWidth={sw(4)} lineCap="round" lineJoin="round"
          hitStrokeWidth={sw(14)} onClick={pick} onTap={tap(pick)} />
        {outline}
      </Group>
    );
  }
  if (m.kind === "highlight") {
    return (
      <Group>
        <Rect x={box.x} y={box.y} width={box.w} height={box.h} fill={`${m.color}55`} onClick={pick} onTap={tap(pick)} />
        {outline}
      </Group>
    );
  }
  if (m.kind === "note") {
    const [x, y] = m.points[0];
    return (
      <Label x={x} y={y} onClick={pick} onTap={tap(pick)}>
        <Tag fill="#fef9c3" stroke={m.color} strokeWidth={sw(1.5)} cornerRadius={sw(3)} />
        <Text text={m.text || ""} fontSize={sw(14)} padding={sw(5)} fill="#1f2937" />
      </Label>
    );
  }
  return <MarkupPicture m={m} box={box} sw={sw} selected={selected} onPick={pick} onTap={tap(pick)} />;
}

/** A picture markup: its data URL is loaded once, then drawn in its box. */
function MarkupPicture({ m, box, sw, selected, onPick, onTap }: {
  m: SheetMarkup; box: { x: number; y: number; w: number; h: number }; sw: (px: number) => number; selected: boolean;
  onPick: (e: Press) => void; onTap: (e: Konva.KonvaEventObject<Event>) => void;
}) {
  const [img, setImg] = useState<HTMLImageElement | null>(null);
  useEffect(() => {
    if (!m.data) return;
    const i = new window.Image();
    i.onload = () => setImg(i);
    i.src = m.data;
    return () => { i.onload = null; };
  }, [m.data]);
  return (
    <Group>
      {img && <KImage image={img} x={box.x} y={box.y} width={box.w} height={box.h} onClick={onPick} onTap={onTap} />}
      {selected && <Rect x={box.x - sw(5)} y={box.y - sw(5)} width={box.w + sw(10)} height={box.h + sw(10)} stroke="#2563eb"
        dash={[sw(6), sw(4)]} strokeWidth={sw(1.5)} listening={false} />}
    </Group>
  );
}
