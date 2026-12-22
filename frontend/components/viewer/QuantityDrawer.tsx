"use client";

import { Fragment, useEffect, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";
import type { Classification, SheetSummary, Trade } from "@/lib/types";

type Row = SheetSummary["rows"][number] & { sheet_id: string; plan: string; category: string; waste: number; total: number };
type NumberKey = "item_count" | "wall_sqft" | "board_sqft" | "board_sheets" | "studs" | "track_lf" | "screws" | "tape_lf" | "mud_buckets";

/** Extra columns for the drywall takeoff, off until chosen in Columns. */
const EXTRA: { key: NumberKey; label: string }[] = [
  { key: "item_count", label: "Items" }, { key: "wall_sqft", label: "Wall sq ft" }, { key: "board_sqft", label: "Board sq ft" },
  { key: "board_sheets", label: "Sheets" }, { key: "studs", label: "Studs" }, { key: "track_lf", label: "Track ft" },
  { key: "screws", label: "Screws" }, { key: "tape_lf", label: "Tape ft" }, { key: "mud_buckets", label: "Mud buckets" },
];
const ROOF_EXTRA: { key: NumberKey; label: string }[] = [
  { key: "item_count", label: "Items" },
  { key: "wall_sqft", label: "Surface sq ft" },
  { key: "board_sqft", label: "Total w/ Waste" },
  { key: "board_sheets", label: "Roofing Squares" },
];
const KINDS = [["linear", "Walls"], ["area", "Areas"], ["count", "Counts"], ["finish", "Finishes"], ["assembly", "Assemblies"]] as const;
const ROOF_KINDS = [["linear", "Ridges & Flashing"], ["area", "Roof Areas"], ["count", "Penetrations"]] as const;
type KindFilter = (typeof KINDS)[number][0] | "all";
const CATEGORY = { linear: "Walls", area: "Areas", count: "Counts" } as const;
const FINISH = /floor|ceiling|finish|paint|soffit|tile|carpet|gwb/i;
const n = (value: number) => (Math.round(value * 10) / 10).toLocaleString();
const HEIGHT_KEY = "cl-quantities-height";
const SMALLEST = 150;

/**
 * The quantity table under the plan, opened with the arrow at the very bottom: what was taken off, with the plan and
 * kind filters, grouping, a choice of columns, search, totals and the exports. Every number is read from the takeoff.
 */
export default function QuantityDrawer({ trade = "drywall", floors, classes, currentId, hidden, onShow, open, onOpen, onOpenPlan, onExport }: {
  trade?: Trade;
  floors: SheetSummary[] | null; classes: Classification[]; currentId: string; hidden: Set<string>; onShow: (ids: string[], show: boolean) => void;
  open: boolean; onOpen: (open: boolean) => void;
  onOpenPlan: (sheetId: string) => void; onExport: (kind: "xlsx" | "csv" | "pdf") => void;
}) {
  const [everywhere, setEverywhere] = useState(true);
  const [kind, setKind] = useState<KindFilter>("all");
  const [find, setFind] = useState("");
  const [planFind, setPlanFind] = useState("");
  const [typeFind, setTypeFind] = useState("");
  const [group, setGroup] = useState<"none" | "category" | "plan" | "type">("none");
  const [shownExtra, setShownExtra] = useState<Set<NumberKey>>(new Set());
  const [menu, setMenu] = useState<"columns" | "filters" | "settings" | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [rowMenu, setRowMenu] = useState<string | null>(null);
  const bar = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!menu && !rowMenu) return;
    const away = (e: PointerEvent) => { if (!(e.target as HTMLElement).closest(".qd-menu-host")) { setMenu(null); setRowMenu(null); } };
    window.addEventListener("pointerdown", away);
    return () => window.removeEventListener("pointerdown", away);
  }, [menu, rowMenu]);

  // The list is dragged to any height with the cursor, up to the top bar; a plain click opens and closes it.
  const root = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState<number | null>(null); // null: the usual height
  const [dragging, setDragging] = useState(false);
  const drag = useRef<{ y: number; from: number; moved: boolean } | null>(null);
  const dragged = useRef(false);
  /** The tallest the list may be: it sits on the bottom edge and may cover the plan up to under the top bar. */
  const tallest = () => Math.max(SMALLEST, (root.current?.getBoundingClientRect().bottom || window.innerHeight) - 62);
  const size = (px: number) => Math.round(Math.min(tallest(), Math.max(SMALLEST, px)));
  const usual = () => size(Math.min(window.innerHeight * 0.34, 330));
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

  const byId = new Map(classes.map((c) => [c.id, c]));
  const categoryLabel = trade === "roofing"
    ? { linear: "Ridge / Flashing", area: "Roof Area", count: "Penetration" } as const
    : CATEGORY;
  const rows: Row[] = (floors || []).flatMap((f) => f.rows.map((r) => {
    const waste = byId.get(r.classification_id)?.waste_pct ?? 0;
    return { ...r, sheet_id: f.sheet_id, plan: `${f.number} ${f.title || ""}`.trim(), category: categoryLabel[r.kind] || "", waste, total: r.quantity * (1 + waste / 100) };
  }));
  const kindOk = (r: Row) => kind === "all" || (kind === "finish" ? r.kind === "area" && FINISH.test(r.name) : kind === "assembly" ? r.kind === "linear" && !!byId.get(r.classification_id)?.build : r.kind === kind);
  const q = find.trim().toLowerCase();
  const shown = rows.filter((r) => (everywhere || r.sheet_id === currentId) && kindOk(r)
    && r.plan.toLowerCase().includes(planFind.trim().toLowerCase())
    && `${r.tag} ${r.name}`.toLowerCase().includes(typeFind.trim().toLowerCase())
    && (!q || `${r.category} ${r.tag} ${r.name} ${r.plan} ${r.unit}`.toLowerCase().includes(q)));
  const extraPool = trade === "roofing" ? ROOF_EXTRA : EXTRA;
  const extra = extraPool.filter((c) => (trade === "roofing" && c.key === "board_sheets") || shownExtra.has(c.key));
  const groups: { name: string; rows: Row[] }[] = [];
  for (const r of shown) {
    const name = group === "category" ? r.category : group === "plan" ? r.plan : group === "type" ? r.tag || r.name : "";
    const found = groups.find((g) => g.name === name);
    if (found) found.rows.push(r);
    else groups.push({ name, rows: [r] });
  }
  const keyOf = (r: Row) => `${r.sheet_id}:${r.classification_id}`;
  /** Feet, square feet and counts are never added together: with more than one unit a quantity has no total. */
  const sum = (list: Row[], pick: (r: Row) => number) => {
    if (new Set(list.map((r) => r.unit)).size > 1) return "—";
    return `${n(list.reduce((s2, r) => s2 + pick(r), 0))} ${list[0]?.unit || ""}`.trim();
  };
  const allPicked = shown.length > 0 && shown.every((r) => picked.has(keyOf(r)));
  const flip = (m: "columns" | "filters" | "settings") => setMenu((v) => (v === m ? null : m));
  const chip = (id: KindFilter, label: string) => (
    <button key={id} type="button" className={kind === id ? "on" : ""} onClick={() => setKind(kind === id ? "all" : id)}>{label}</button>
  );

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
        <header className="qd-bar" ref={bar}>
          <div className="qd-chips" role="group" aria-label="Which plans">
            <button type="button" className={everywhere ? "on" : ""} onClick={() => setEverywhere(true)}>All Plans</button>
            <button type="button" className={everywhere ? "" : "on"} onClick={() => setEverywhere(false)}>This Plan</button>
          </div>
          <div className="qd-chips plain" role="group" aria-label="Kind">{(trade === "roofing" ? ROOF_KINDS : KINDS).map(([id, label]) => chip(id, label))}</div>
          <label className="qd-select">Group by:
            <select value={group} onChange={(e) => setGroup(e.target.value as typeof group)} aria-label="Group by">
              <option value="none">None</option>
              <option value="category">Category</option>
              <option value="plan">{trade === "roofing" ? "Roof sheet" : "Floor plan"}</option>
              <option value="type">{trade === "roofing" ? "Condition" : "Wall type"}</option>
            </select>
          </label>
          <div className="qd-menu-host">
            <button type="button" className="qd-tool" aria-expanded={menu === "columns"} onClick={() => flip("columns")}><Icon name="list" size={14} /> Columns</button>
            {menu === "columns" && (
              <div className="qd-pop" role="group" aria-label="Columns">
                {extraPool.map((c) => (
                  <label key={c.key}>
                    <input type="checkbox" checked={extra.some((x) => x.key === c.key)} onChange={() => setShownExtra((s2) => {
                      const next = new Set(s2);
                      if (!next.delete(c.key)) next.add(c.key);
                      return next;
                    })} /> {c.label}
                  </label>
                ))}
              </div>
            )}
          </div>
          <div className="qd-menu-host">
            <button type="button" className="qd-tool" aria-expanded={menu === "filters"} onClick={() => flip("filters")}><Icon name="filter" size={14} /> Filters</button>
            {menu === "filters" && (
              <div className="qd-pop qd-filters" role="group" aria-label="Filters">
                <label>Floor plan<input value={planFind} onChange={(e) => setPlanFind(e.target.value)} placeholder="Part of a plan name" /></label>
                <label>Description<input value={typeFind} onChange={(e) => setTypeFind(e.target.value)} placeholder="Part of a wall type" /></label>
                <button type="button" onClick={() => { setPlanFind(""); setTypeFind(""); }}>Clear filters</button>
              </div>
            )}
          </div>
          <label className="qd-search">
            <Icon name="search" size={14} />
            <input type="search" value={find} onChange={(e) => setFind(e.target.value)} placeholder="Search items..." aria-label="Search items" />
          </label>
          <span className="spacer" />
          <button type="button" className="qd-tool" onClick={() => onExport("xlsx")}><Icon name="excel" size={14} /> Excel</button>
          <button type="button" className="qd-tool" onClick={() => onExport("csv")}><Icon name="list" size={14} /> CSV</button>
            {trade !== "roofing" && <button type="button" className="qd-tool" onClick={() => onExport("pdf")}><Icon name="pdf" size={14} /> PDF</button>}
          <div className="qd-menu-host">
            <button type="button" className="qd-tool qd-gear" aria-expanded={menu === "settings"} onClick={() => flip("settings")} aria-label="Table settings" title="Table settings"><Icon name="gear" size={15} /></button>
            {menu === "settings" && (
              <div className="qd-pop qd-pop-right" role="menu">
                <button type="button" role="menuitem" onClick={() => { setMenu(null); setHeight(full ? usual() : tallest()); }}>{full ? "Back to the usual height" : "Take the list to the top"}</button>
                <button type="button" role="menuitem" onClick={() => { setMenu(null); setKind("all"); setFind(""); setPlanFind(""); setTypeFind(""); setGroup("none"); setEverywhere(true); }}>Reset filters</button>
              </div>
            )}
          </div>
        </header>
        <div className="qd-scroll">
          <table>
            <thead>
              <tr>
                <th className="qd-check"><input type="checkbox" checked={allPicked} aria-label="Select all rows"
                  onChange={() => setPicked(allPicked ? new Set() : new Set(shown.map(keyOf)))} /></th>
                <th>Category</th>
                <th>Description</th>
                <th>Unit</th>
                <th className="num">Quantity</th>
                <th className="num">Waste %</th>
                <th className="num">Total Qty</th>
                {extra.map((c) => <th key={c.key} className="num">{c.label}</th>)}
                <th className="qd-more" />
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => (
                <Fragment key={g.name || "all"}>
                  {group !== "none" && (
                    <tr className="qd-sub">
                      <td colSpan={4}>{g.name} · {g.rows.length}</td>
                      <td className="num">{sum(g.rows, (r) => r.quantity)}</td>
                      <td />
                      <td className="num">{sum(g.rows, (r) => r.total)}</td>
                      {extra.map((c) => <td key={c.key} className="num">{n(g.rows.reduce((s2, r) => s2 + r[c.key], 0))}</td>)}
                      <td />
                    </tr>
                  )}
                  {g.rows.map((r) => {
                    const key = keyOf(r);
                    const off = hidden.has(r.classification_id);
                    return (
                      <tr key={key} className={off ? "off" : ""}>
                        <td className="qd-check"><input type="checkbox" checked={picked.has(key)} aria-label={`Select ${r.tag || r.name}`}
                          onChange={() => setPicked((s2) => { const next = new Set(s2); if (!next.delete(key)) next.add(key); return next; })} /></td>
                        <td><i className="qd-dot" style={{ background: r.color }} />{r.category}</td>
                        <td title={r.plan}>
                          {r.tag && !r.name.startsWith(r.tag) ? `${r.tag} ${r.name}` : r.name}
                          {r.missing_scale ? <b className="qd-warn"> scale missing</b> : null}
                          {everywhere && r.sheet_id !== currentId && <span className="qd-plan"> · {r.plan}</span>}
                        </td>
                        <td>{r.unit}</td>
                        <td className="num">{n(r.quantity)}</td>
                        <td className="num">{n(r.waste)}%</td>
                        <td className="num">{n(r.total)}</td>
                        {extra.map((c) => <td key={c.key} className="num">{n(r[c.key])}</td>)}
                        <td className="qd-more qd-menu-host">
                          <button type="button" aria-label="Row actions" aria-expanded={rowMenu === key} onClick={() => setRowMenu(rowMenu === key ? null : key)}>⋮</button>
                          {rowMenu === key && (
                            <div className="qd-pop qd-pop-right" role="menu">
                              <button type="button" role="menuitem" onClick={() => { setRowMenu(null); onShow([r.classification_id], off); }}>{off ? "Show on the plan" : "Hide on the plan"}</button>
                              {r.sheet_id !== currentId && <button type="button" role="menuitem" onClick={() => { setRowMenu(null); onOpenPlan(r.sheet_id); }}>Open {r.plan}</button>}
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </Fragment>
              ))}
            </tbody>
            {shown.length > 0 && (
              <tfoot>
                <tr>
                  <td colSpan={4}>{picked.size ? `Total (${picked.size} selected shown with all)` : "Total"}</td>
                  <td className="num">{sum(shown, (r) => r.quantity)}</td>
                  <td />
                  <td className="num">{sum(shown, (r) => r.total)}</td>
                  {extra.map((c) => <td key={c.key} className="num">{n(shown.reduce((s2, r) => s2 + r[c.key], 0))}</td>)}
                  <td />
                </tr>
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
