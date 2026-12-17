"use client";

import { useMemo } from "react";
import type { SheetSummary } from "@/lib/types";

type Row = SheetSummary["rows"][number] & { plan: string };

/** Compact, unit-safe quantity insight for the active plan or complete project. */
export default function QuantityCharts({ floors, currentId, project = false }: {
  floors: SheetSummary[] | null; currentId: string; project?: boolean;
}) {
  const rows = useMemo<Row[]>(() => (floors || [])
    .filter((floor) => project || floor.sheet_id === currentId)
    .flatMap((floor) => floor.rows.map((row) => ({ ...row, plan: `${floor.number}${floor.title ? ` · ${floor.title}` : ""}` })))
    .filter((row) => row.quantity > 0), [floors, currentId, project]);
  const groups = useMemo(() => {
    const units = new Map<string, Row[]>();
    rows.forEach((row) => units.set(row.unit, [...(units.get(row.unit) || []), row]));
    return [...units.entries()].map(([unit, entries]) => ({
      unit,
      total: entries.reduce((sum, row) => sum + row.quantity, 0),
      entries: entries.sort((a, b) => b.quantity - a.quantity).slice(0, 10),
    }));
  }, [rows]);
  const format = (n: number) => n.toLocaleString(undefined, { maximumFractionDigits: 1 });

  return (
    <section className="insights-panel" aria-label="Quantity insights">
      <div className="insights-title"><div><small>ESTIMATE OVERVIEW</small><h3>{project ? "Project quantities" : "Sheet quantities"}</h3></div>
        <span className="insights-scope">{project ? "ALL SHEETS" : "ACTIVE SHEET"}</span></div>
      {!floors ? <p className="insights-empty">Loading quantities…</p> : !rows.length ? (
        <div className="insights-empty"><b>No quantities yet</b><span>Trace a wall, area, or count on this plan. Totals will appear here.</span></div>
      ) : groups.map(({ unit, total, entries }) => {
        const max = entries[0]?.quantity || 1;
        return <section className="insight-unit" key={unit}>
          <header><b>{unit}</b><strong>{format(total)} {unit}</strong></header>
          {entries.map((row) => <div className="insight-row" key={`${row.classification_id}:${row.plan}`}>
            <div><i style={{ background: row.color }} /><span title={`${row.plan}: ${row.tag || row.name}`}>{row.tag || row.name}</span><b>{format(row.quantity)}</b></div>
            <span className="insight-meter"><i style={{ width: `${Math.max(3, row.quantity / max * 100)}%`, background: row.color }} /></span>
            {project && <small>{row.plan}</small>}
          </div>)}
        </section>;
      })}
      <div className="insights-foot"><span>Measured types <b>{rows.length}</b></span><span>Measured items <b>{rows.reduce((n, row) => n + row.item_count, 0)}</b></span></div>
    </section>
  );
}
