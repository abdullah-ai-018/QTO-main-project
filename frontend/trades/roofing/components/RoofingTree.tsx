"use client";

import type { Classification, Sheet, TakeoffItem } from "@/lib/types";
import type { RoofingCalculation, RoofingItemConfig, RoofingLevel, RoofingSheetMeta } from "../lib/types";

interface Props {
  sheets: Sheet[];
  sheetsMeta: RoofingSheetMeta[];
  levels: RoofingLevel[];
  classes: Classification[];
  items: TakeoffItem[];
  itemConfigs: RoofingItemConfig[];
  calculations: RoofingCalculation[];
  currentId: string;
  selectedId: string | null;
  hidden: Set<string>;
  onShow: (ids: string[], show: boolean) => void;
  onOpenPlan: (sheetId: string) => void;
  onSelectPiece: (itemId: string) => void;
  onDraw: (c: Classification) => void;
}

export default function RoofingTree({
  sheets,
  sheetsMeta,
  levels,
  classes,
  items,
  itemConfigs,
  calculations,
  currentId,
  selectedId,
  hidden,
  onShow,
  onOpenPlan,
  onSelectPiece,
  onDraw,
}: Props) {
  const metaBySheet = new Map(sheetsMeta.map((m) => [m.sheet_id, m]));
  const cfgByItem = new Map(itemConfigs.map((c) => [c.item_id, c]));
  const calcByItem = new Map<string, RoofingCalculation[]>();
  for (const c of calculations) {
    const arr = calcByItem.get(c.item_id) || [];
    arr.push(c);
    calcByItem.set(c.item_id, arr);
  }
  const levelById = new Map(levels.map((l) => [l.id, l]));
  const classById = new Map(classes.map((c) => [c.id, c]));

  const groups = new Map<string, Sheet[]>();
  for (const s of sheets) {
    const m = metaBySheet.get(s.id);
    const cat = m?.detected_page_type || "Other / Unknown";
    const list = groups.get(cat) || [];
    list.push(s);
    groups.set(cat, list);
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div className="rf-card">
        <div className="rf-card-head">
          <span>Drawings by Roofing Category ({sheets.length})</span>
        </div>
        {Array.from(groups.entries()).map(([cat, groupSheets]) => (
          <div key={cat} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div className="xs muted" style={{ fontWeight: 700, textTransform: "uppercase" }}>{cat}</div>
            {groupSheets.map((s) => {
              const m = metaBySheet.get(s.id);
              const isCur = s.id === currentId;
              return (
                <button
                  key={s.id}
                  type="button"
                  onClick={() => onOpenPlan(s.id)}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 6,
                    padding: "5px 8px",
                    borderRadius: 6,
                    border: isCur ? "1px solid #fce011" : "1px solid var(--border, #2a3241)",
                    background: isCur ? "rgba(252,224,17,0.08)" : "transparent",
                    color: "inherit",
                    cursor: "pointer",
                    textAlign: "left",
                    opacity: m?.is_superseded ? 0.55 : 1,
                  }}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    <strong>{s.number || `P-${s.page_index + 1}`}</strong> {s.title || ""}
                  </span>
                  <span className="xs muted">
                    {m?.is_superseded ? "Superseded" : m?.default_pitch || m?.roof_system || ""}
                  </span>
                </button>
              );
            })}
          </div>
        ))}
      </div>

      <div className="rf-card">
        <div className="rf-card-head">
          <span>Current Sheet Elements ({items.length})</span>
        </div>
        {items.length === 0 ? (
          <p className="xs muted" style={{ margin: 0 }}>No Roofing markings on this sheet yet.</p>
        ) : (
          items.map((it) => {
            const cond = classById.get(it.classification_id);
            const cfg = cfgByItem.get(it.id);
            const snaps = calcByItem.get(it.id) || [];
            const baseSnap = snaps.find((x) => x.component_key === "base") || snaps[0];
            const lvl = cfg?.level_id ? levelById.get(cfg.level_id) : null;
            const status = cfg?.approval_status || "pending";
            const isSel = it.id === selectedId;
            return (
              <div
                key={it.id}
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 6,
                  padding: "6px 8px",
                  borderRadius: 6,
                  border: isSel ? "1px solid #fce011" : "1px solid var(--border, #2a3241)",
                  background: isSel ? "rgba(252,224,17,0.08)" : "transparent",
                }}
              >
                <button
                  type="button"
                  onClick={() => onSelectPiece(it.id)}
                  style={{ flex: 1, textAlign: "left", background: "transparent", border: 0, color: "inherit", cursor: "pointer", padding: 0 }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <span style={{ width: 9, height: 9, borderRadius: 2, background: cond?.color || "#d97706" }} />
                    <strong>{cond?.name || it.kind}</strong>
                  </div>
                  <div className="xs muted">
                    {baseSnap?.total_quantity != null ? `${baseSnap.total_quantity.toFixed(1)} ${baseSnap.unit}` : "Pending"}
                    {lvl ? ` · ${lvl.name}` : ""}
                    {cfg?.pitch ? ` · ${cfg.pitch}` : ""}
                  </div>
                </button>
                <span className={`rf-badge ${status}`}>{status}</span>
              </div>
            );
          })
        )}
      </div>

      {classes.length > 0 && (
        <div className="rf-card">
          <div className="rf-card-head"><span>Quick Visibility &amp; Draw</span></div>
          {classes.map((c) => {
            const visible = !hidden.has(c.id);
            return (
              <div key={c.id} style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <input
                  type="checkbox"
                  checked={visible}
                  onChange={(e) => onShow([c.id], e.target.checked)}
                  aria-label={`Toggle ${c.name}`}
                />
                <button
                  type="button"
                  onClick={() => onDraw(c)}
                  style={{ flex: 1, textAlign: "left", background: "transparent", border: 0, color: "inherit", cursor: "pointer" }}
                >
                  {c.name}
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
