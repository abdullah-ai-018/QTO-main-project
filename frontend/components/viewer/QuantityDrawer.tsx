"use client";

import { Fragment, useEffect, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";
import type { SheetSummary } from "@/lib/types";

type Row = SheetSummary["rows"][number] & { sheet_id: string; plan: string };
type NumberKey = "quantity" | "item_count" | "wall_sqft" | "board_sqft" | "board_sheets" | "studs" | "track_lf" | "screws" | "tape_lf" | "mud_buckets";

const NUMBERS: { key: NumberKey; label: string }[] = [
  { key: "quantity", label: "Quantity" }, { key: "item_count", label: "Items" }, { key: "wall_sqft", label: "Wall sq ft" },
  { key: "board_sqft", label: "Board sq ft" }, { key: "board_sheets", label: "Sheets" }, { key: "studs", label: "Studs" },
  { key: "track_lf", label: "Track ft" }, { key: "screws", label: "Screws" }, { key: "tape_lf", label: "Tape ft" }, { key: "mud_buckets", label: "Mud buckets" },
];
const KINDS = [["all", "All"], ["linear", "Walls"], ["area", "Areas"], ["count", "Counts"]] as const;
const n = (value: number) => (Math.round(value * 10) / 10).toLocaleString();
const HEIGHT_KEY = "cl-quantities-height";
const SMALLEST = 150;

/**
 * The quantity list under the plan, opened with the arrow at the very bottom: what was taken off, by floor plan and
 * wall type, with filters, grouping, a choice of columns, totals and the exports.
 */
export default function QuantityDrawer({ floors, currentId, hidden, open, onOpen, onOpenPlan, onExport }: {
  floors: SheetSummary[] | null; currentId: string; hidden: Set<string>; open: boolean; onOpen: (open: boolean) => void;
  onOpenPlan: (sheetId: string) => void; onExport: (kind: "xlsx" | "csv" | "pdf") => void;
}) {
  const [everywhere, setEverywhere] = useState(true);
  const [kind, setKind] = useState<(typeof KINDS)[number][0]>("all");
  const [planFind, setPlanFind] = useState("");
  const [typeFind, setTypeFind] = useState("");
  const [group, setGroup] = useState<"none" | "plan" | "type">("none");
  const [off, setOff] = useState<Set<NumberKey>>(new Set());
  const [choosing, setChoosing] = useState(false);

  // The list is dragged to any height with the cursor, up to the top bar; a plain click opens and closes it.
  const root = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState<number | null>(null); // null: the usual height
  const [dragging, setDragging] = useState(false);
  const drag = useRef<{ y: number; from: number; moved: boolean } | null>(null);
  const dragged = useRef(false);
  /** The room above the list: it may cover the plan up to under the top bar. */
  const tallest = () => Math.max(SMALLEST, (root.current?.getBoundingClientRect().top || window.innerHeight) - 62);
  const size = (px: number) => Math.round(Math.min(tallest(), Math.max(SMALLEST, px)));
  const usual = () => size(Math.min(window.innerHeight * 0.46, 430));
  useEffect(() => {
    const kept = Number(localStorage.getItem(HEIGHT_KEY));
    if (kept >= SMALLEST) setHeight(Math.min(kept, window.innerHeight - 90));
  }, []);
  useEffect(() => { if (height) localStorage.setItem(HEIGHT_KEY, String(height)); }, [height]);
  const press = (e: React.PointerEvent<HTMLElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { y: e.clientY, from: open ? height || usual() : 0, moved: false };
    dragged.current = false;
  };
  const move = (e: React.PointerEvent<HTMLElement>) => {
    const d = drag.current;
    if (!d) return;
    const by = d.y - e.clientY;
    if (!d.moved && Math.abs(by) < 5) return;
    d.moved = dragged.current = true;
    setDragging(true);
    const next = d.from + by;
    if (next < SMALLEST - 60) { onOpen(false); return; }
    if (!open) onOpen(true);
    setHeight(size(next));
  };
  const release = () => { drag.current = null; setDragging(false); };
  const full = open && !!height && root.current !== null && height >= tallest() - 4;

  const rows: Row[] = (floors || []).flatMap((f) => f.rows.map((r) => ({ ...r, sheet_id: f.sheet_id, plan: `${f.number} ${f.title || ""}`.trim() })));
  const shown = rows.filter((r) => (everywhere || r.sheet_id === currentId) && (kind === "all" || r.kind === kind)
    && r.plan.toLowerCase().includes(planFind.trim().toLowerCase())
    && `${r.tag} ${r.name}`.toLowerCase().includes(typeFind.trim().toLowerCase()));
  const columns = NUMBERS.filter((c) => !off.has(c.key));
  const groups: { name: string; rows: Row[] }[] = [];
  for (const r of shown) {
    const name = group === "plan" ? r.plan : group === "type" ? r.tag || r.name : "";
    const found = groups.find((g) => g.name === name);
    if (found) found.rows.push(r);
    else groups.push({ name, rows: [r] });
  }
  /** Feet, square feet and counts are never added together: with more than one unit the quantity has no total. */
  const total = (list: Row[], key: NumberKey) => {
    if (key === "quantity" && new Set(list.map((r) => r.unit)).size > 1) return "—";
    const sum = list.reduce((s, r) => s + r[key], 0);
    return key === "quantity" && list[0] ? `${n(sum)} ${list[0].unit}` : n(sum);
  };

  return (
    <div ref={root} className={`qd ${open ? "open" : ""} ${dragging ? "dragging" : ""}`} style={height ? { "--qd-h": `${height}px` } as React.CSSProperties : undefined}>
      <button type="button" className="qd-handle" aria-expanded={open} aria-controls="qd-panel"
        onPointerDown={press} onPointerMove={move} onPointerUp={release} onPointerCancel={release}
        onClick={() => { if (!dragged.current) onOpen(!open); dragged.current = false; }}
        onKeyDown={(e) => {
          if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
          e.preventDefault();
          onOpen(true);
          setHeight(size((height || usual()) + (e.key === "ArrowUp" ? 60 : -60)));
        }}
        title={open ? "Drag to resize, click to close" : "Click to open, or drag up"}>
        <i aria-hidden="true" /><span>Quantities</span>
        {!open && rows.length > 0 && <em>{rows.length}</em>}
      </button>
      <section id="qd-panel" className="qd-panel" aria-label="Quantities" aria-hidden={!open}>
        <div className="qd-grip" onPointerDown={press} onPointerMove={move} onPointerUp={release} onPointerCancel={release} aria-hidden="true" />
        <header className="qd-bar">
          <div className="qd-seg" role="group" aria-label="Which plans">
            <button type="button" className={everywhere ? "on" : ""} onClick={() => setEverywhere(true)}>All plans</button>
            <button type="button" className={everywhere ? "" : "on"} onClick={() => setEverywhere(false)}>This plan</button>
          </div>
          <div className="qd-seg" role="group" aria-label="Kind">
            {KINDS.map(([id, label]) => <button key={id} type="button" className={kind === id ? "on" : ""} onClick={() => setKind(id)}>{label}</button>)}
          </div>
          <label className="qd-group">Group by{" "}
            <select value={group} onChange={(e) => setGroup(e.target.value as typeof group)}>
              <option value="none">Nothing</option>
              <option value="plan">Floor plan</option>
              <option value="type">Wall type</option>
            </select>
          </label>
          <div className="qd-cols">
            <button type="button" aria-expanded={choosing} onClick={() => setChoosing((v) => !v)}><Icon name="list" size={14} /> Columns</button>
            {choosing && (
              <div role="group" aria-label="Columns">
                {NUMBERS.map((c) => (
                  <label key={c.key}>
                    <input type="checkbox" checked={!off.has(c.key)} onChange={() => setOff((s) => {
                      const next = new Set(s);
                      if (!next.delete(c.key)) next.add(c.key);
                      return next;
                    })} /> {c.label}
                  </label>
                ))}
              </div>
            )}
          </div>
          <span className="spacer" />
          <button type="button" onClick={() => onExport("xlsx")}><Icon name="excel" size={14} /> Excel</button>
          <button type="button" onClick={() => onExport("csv")}><Icon name="list" size={14} /> CSV</button>
          <button type="button" onClick={() => onExport("pdf")}><Icon name="pdf" size={14} /> PDF</button>
          <button type="button" onClick={() => setHeight(full ? usual() : tallest())} title={full ? "Back to half the screen" : "Take the list to the top"}>
            <Icon name="fit" size={14} /> {full ? "Smaller" : "Full"}
          </button>
        </header>
        <div className="qd-scroll">
          <table>
            <thead>
              <tr>
                <th>Floor plan<input value={planFind} onChange={(e) => setPlanFind(e.target.value)} placeholder="Filter" aria-label="Filter by floor plan" /></th>
                <th>Wall type<input value={typeFind} onChange={(e) => setTypeFind(e.target.value)} placeholder="Filter" aria-label="Filter by wall type" /></th>
                {columns.map((c) => <th key={c.key} className="num">{c.label}</th>)}
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => (
                <Fragment key={g.name || "all"}>
                  {group !== "none" && (
                    <tr className="qd-sub">
                      <td colSpan={2}>{g.name} · {g.rows.length}</td>
                      {columns.map((c) => <td key={c.key} className="num">{total(g.rows, c.key)}</td>)}
                    </tr>
                  )}
                  {g.rows.map((r) => (
                    <tr key={`${r.sheet_id}:${r.classification_id}`} className={hidden.has(r.classification_id) ? "off" : ""}>
                      <td>
                        {r.sheet_id === currentId ? <span title={r.plan}>{r.plan}</span>
                          : <button type="button" className="qd-link" onClick={() => onOpenPlan(r.sheet_id)} title={`Open ${r.plan}`}>{r.plan}</button>}
                      </td>
                      <td><i className="qd-dot" style={{ background: r.color }} />{r.tag || r.name}{r.missing_scale ? <b className="qd-warn"> scale missing</b> : null}</td>
                      {columns.map((c) => <td key={c.key} className="num">{n(r[c.key])}{c.key === "quantity" ? ` ${r.unit}` : ""}</td>)}
                    </tr>
                  ))}
                </Fragment>
              ))}
            </tbody>
            {shown.length > 0 && (
              <tfoot>
                <tr><td colSpan={2}>Total</td>{columns.map((c) => <td key={c.key} className="num">{total(shown, c.key)}</td>)}</tr>
              </tfoot>
            )}
          </table>
          {shown.length === 0 && (
            <p className="qd-empty">{!floors ? "Reading quantities…" : rows.length ? "Nothing matches these filters." : "Nothing is traced yet. Trace a wall and its quantities appear here."}</p>
          )}
        </div>
      </section>
    </div>
  );
}
