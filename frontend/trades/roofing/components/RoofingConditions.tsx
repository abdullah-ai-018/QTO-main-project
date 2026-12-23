"use client";

import { useMemo, useState } from "react";
import Icon from "@/components/layout/Icon";
import type { Classification } from "@/lib/types";
import type { RoofingConditionType } from "../lib/types";

interface Props {
  types: RoofingConditionType[];
  conditions: Classification[];
  activeId: string | null;
  busy: boolean;
  onAdd: (type: RoofingConditionType, name: string) => Promise<void>;
  onPick: (c: Classification) => void;
  onDelete: (c: Classification) => void;
}

export default function RoofingConditions({ types, conditions, activeId, busy, onAdd, onPick, onDelete }: Props) {
  const [selectedTypeKey, setSelectedTypeKey] = useState<string>("");
  const [name, setName] = useState("");
  const [filterCat, setFilterCat] = useState("all");

  const effectiveType = useMemo(() => {
    return types.find((t) => t.key === selectedTypeKey) || types[0] || null;
  }, [types, selectedTypeKey]);

  const categories = useMemo(() => {
    const s = new Set<string>();
    for (const t of types) s.add(t.category);
    return ["all", ...Array.from(s)];
  }, [types]);

  const filteredTypes = useMemo(() => {
    if (filterCat === "all") return types;
    return types.filter((t) => t.category === filterCat);
  }, [types, filterCat]);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!effectiveType) return;
    const label = name.trim() || effectiveType.label;
    await onAdd(effectiveType, label);
    setName("");
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <form onSubmit={handleCreate} className="rf-card">
        <div className="rf-card-head">
          <span>Add Roofing Condition</span>
          <span className="xs muted">{types.length} types</span>
        </div>

        <div className="rf-field">
          <label>Category Filter</label>
          <select value={filterCat} onChange={(e) => setFilterCat(e.target.value)} aria-label="Condition category">
            {categories.map((cat) => (
              <option key={cat} value={cat}>{cat === "all" ? "All Categories" : cat}</option>
            ))}
          </select>
        </div>

        <div className="rf-field">
          <label>Condition Type (from /trades/roofing/condition-types)</label>
          <select
            value={effectiveType?.key || ""}
            onChange={(e) => setSelectedTypeKey(e.target.value)}
            aria-label="Roofing condition type"
          >
            {filteredTypes.map((t) => (
              <option key={t.key} value={t.key}>
                {t.label} ({t.kind} · {t.unit})
              </option>
            ))}
          </select>
        </div>

        <div className="rf-field">
          <label>Condition Name</label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={effectiveType?.label || "Main Roof Field"}
          />
        </div>

        {effectiveType && (
          <p className="xs muted" style={{ margin: 0 }}>{effectiveType.hint}</p>
        )}

        <button type="submit" className="primary small" disabled={busy || !effectiveType}>
          <Icon name="plus" size={13} /> Add &amp; Draw
        </button>
      </form>

      <div className="rf-card">
        <div className="rf-card-head">
          <span>Project Roofing Conditions ({conditions.length})</span>
        </div>
        {conditions.length === 0 ? (
          <p className="xs muted" style={{ margin: 0 }}>
            No Roofing conditions yet. Add one above or pick a tool directly.
          </p>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {conditions.map((c) => {
              const isAct = c.id === activeId;
              return (
                <div
                  key={c.id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 6,
                    padding: "6px 8px",
                    borderRadius: 6,
                    border: isAct ? "1px solid #fce011" : "1px solid var(--border, #2a3241)",
                    background: isAct ? "rgba(252, 224, 17, 0.08)" : "transparent",
                  }}
                >
                  <span style={{ width: 10, height: 10, borderRadius: 3, background: c.color, flexShrink: 0 }} />
                  <button
                    type="button"
                    onClick={() => onPick(c)}
                    style={{ flex: 1, textAlign: "left", background: "transparent", border: 0, color: "inherit", cursor: "pointer", padding: 0 }}
                  >
                    <strong style={{ fontSize: 12 }}>{c.name}</strong>
                    <div className="xs muted">{c.tag || c.kind} · {c.kind}</div>
                  </button>
                  <button
                    type="button"
                    className="ghost icon small"
                    onClick={() => onDelete(c)}
                    title={`Delete ${c.name}`}
                    aria-label={`Delete ${c.name}`}
                  >
                    <Icon name="trash" size={12} />
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
