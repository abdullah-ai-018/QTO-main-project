"use client";

import { useEffect, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";
import { api } from "@/lib/api";
import type { Classification, DrywallTypesResult, Kind } from "@/lib/types";

const PALETTE = ["#1e4d78", "#2f8f5b", "#b42318", "#6b4bb5", "#c2410c", "#0e7490", "#a16207", "#be185d"];

type NumKey = "height_ft" | "sides" | "layers" | "board_width_ft" | "board_length_ft" | "waste_pct" | "stud_spacing_in"
  | "opening_width_ft" | "opening_height_ft" | "schedule_qty";

const SECTIONS: { kind: Kind; title: string; add: string; help: string }[] = [
  { kind: "linear", title: "Wall types", add: "Add wall type",
    help: "Board SF = length × height × sides × layers. Studs and track only when Framing is on." },
  { kind: "area", title: "Ceilings and areas", add: "Add ceiling",
    help: "Board SF = area (minus cutouts) × layers." },
  { kind: "count", title: "Counts and openings", add: "Add count item",
    help: "Give a door or window a size and pick a wall type to take its opening off that wall's board." },
];

export default function ConditionsTable({ projectId }: { projectId: string }) {
  const [rows, setRows] = useState<Classification[]>([]);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState<"idle" | "saving" | "saved">("idle");
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);

  useEffect(() => {
    api<Classification[]>(`/projects/${projectId}/classifications`).then(setRows).catch((e) => setError(e.message));
  }, [projectId]);

  const local = (id: string, patch: Partial<Classification>) =>
    setRows((rs) => rs.map((r) => (r.id === id ? { ...r, ...patch } : r)));

  async function save(id: string, patch: Partial<Classification>) {
    setError("");
    setSaving("saving");
    try {
      const updated = await api<Classification>(`/classifications/${id}`, { method: "PATCH", body: patch });
      local(id, updated);
      setSaving("saved");
      clearTimeout(timer.current);
      timer.current = setTimeout(() => setSaving("idle"), 1800);
    } catch (e) {
      setError((e as Error).message);
      setSaving("idle");
    }
  }

  async function add(kind: Kind) {
    try {
      const c = await api<Classification>(`/projects/${projectId}/classifications`, {
        body: {
          name: kind === "linear" ? "New wall type" : kind === "area" ? "New ceiling" : "New count item",
          kind,
          color: PALETTE[rows.length % PALETTE.length],
          include_framing: kind === "linear",
        },
      });
      setRows([...rows, c]);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const [deciding, setDeciding] = useState(false);
  const [decided, setDecided] = useState("");

  async function decideDrywall() {
    setError("");
    setDecided("");
    setDeciding(true);
    try {
      const r = await api<DrywallTypesResult>(`/projects/${projectId}/ai/drywall-types`, { method: "POST" });
      setRows(r.classifications);
      const open = r.classifications.filter((c) => c.kind === "linear" && c.is_drywall === null).length;
      setDecided(`${r.decided} wall type${r.decided === 1 ? "" : "s"} checked by ${r.model || "Jev"}`
        + (r.manual ? `, ${r.manual} kept as set by hand` : "")
        + (open ? `. ${open} need your decision.` : "."));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDeciding(false);
    }
  }

  async function remove(c: Classification) {
    if (!confirm(`Delete "${c.name}"? Everything measured with it is deleted too.`)) return;
    await api(`/classifications/${c.id}`, { method: "DELETE" });
    setRows(rows.filter((r) => r.id !== c.id));
  }

  const num = (c: Classification, key: NumKey, unit: string, step = "any", width = 64) => (
    <span className="unit-input">
      <input
        type="number"
        step={step}
        min={0}
        style={{ width }}
        aria-label={`${c.name} ${key.replace(/_/g, " ")}`}
        value={Number.isFinite(c[key]) ? (c[key] as number) : ""}
        onChange={(e) => local(c.id, { [key]: e.target.valueAsNumber })}
        onBlur={(e) => Number.isFinite(e.target.valueAsNumber) && save(c.id, { [key]: e.target.valueAsNumber })}
      />
      {unit && <span>{unit}</span>}
    </span>
  );

  const nameCell = (c: Classification) => (
    <td style={{ width: "38%", minWidth: 280 }}>
      <div className="row" style={{ gap: 8 }}>
        <label className="color-dot" style={{ background: c.color }} title="Change colour">
          <input type="color" value={c.color} onChange={(e) => local(c.id, { color: e.target.value })}
            onBlur={(e) => save(c.id, { color: e.target.value })} aria-label={`${c.name} colour`} />
        </label>
        <input className="bare" value={c.name} aria-label="Name" onChange={(e) => local(c.id, { name: e.target.value })}
          onBlur={(e) => e.target.value.trim() && save(c.id, { name: e.target.value.trim() })} />
        {c.source === "ai" && <span className="badge ai" title={c.notes || "Read from the drawings by AI"}>AI</span>}
      </div>
      {c.notes && <div className="xs muted" style={{ marginLeft: 26, marginTop: 2 }}>{c.notes.slice(0, 140)}</div>}
    </td>
  );

  const tagCell = (c: Classification) => (
    <td>
      <input className="bare" style={{ width: 56 }} value={c.tag} placeholder="None" aria-label="Tag"
        title="The tag printed next to walls on the plans, e.g. A1"
        onChange={(e) => local(c.id, { tag: e.target.value })} onBlur={(e) => save(c.id, { tag: e.target.value.trim() })} />
    </td>
  );

  const drywallCell = (c: Classification) => {
    const p = c.drywall_proof;
    const value = c.is_drywall === null ? "" : c.is_drywall ? "yes" : "no";
    const tip = [p?.legend_line && `Legend: ${p.legend_line}`,
      p?.prob != null && `${p.model || "Jev"}: ${Math.round(p.prob * 100)}% drywall (needs over ${Math.round((p.threshold ?? 0.85) * 100)}%)`,
      p?.manual && `Set by hand by ${p.by}`].filter(Boolean).join("\n");
    return (
      <td>
        <span className="row" style={{ gap: 6 }}>
          <select value={value} aria-label={`${c.name} is drywall`} title={tip || "Not decided yet"}
            onChange={(e) => save(c.id, { is_drywall: e.target.value === "" ? null : e.target.value === "yes" })}>
            <option value="">Decide</option><option value="yes">Drywall</option><option value="no">Not drywall</option>
          </select>
          {p?.manual ? <span className="badge" title={tip}>by hand</span>
            : c.drywall_prob != null && (
              <span className={`badge ${c.is_drywall ? "ok" : c.is_drywall === false ? "" : "warn"}`} title={tip}>
                {Math.round(c.drywall_prob * 100)}%
              </span>
            )}
        </span>
      </td>
    );
  };

  const del = (c: Classification) => (
    <td className="num">
      <button className="ghost icon danger" title={`Delete ${c.name}`} aria-label={`Delete ${c.name}`} onClick={() => remove(c)}>
        <Icon name="trash" size={15} />
      </button>
    </td>
  );

  return (
    <div className="stack" style={{ gap: 20 }}>
      <div className="row">
        <p className="muted small" style={{ margin: 0 }}>Changes save when you leave a field. Quantities update everywhere.</p>
        <span className="spacer" />
        <span className="xs muted" role="status">{saving === "saving" ? "Saving..." : saving === "saved" ? "All changes saved" : ""}</span>
      </div>
      {error && <div className="error" role="alert">{error}</div>}

      {SECTIONS.map((sec) => {
        const list = rows.filter((r) => r.kind === sec.kind);
        return (
          <section key={sec.kind} className="panel">
            <div className="panel-head">
              <div>
                <h2 style={{ margin: 0 }}>{sec.title} <span className="xs faint">{list.length}</span></h2>
                <div className="xs muted" style={{ marginTop: 2 }}>{sec.help}</div>
              </div>
              <span className="spacer" />
              {sec.kind === "linear" && list.length > 0 && (
                <button onClick={decideDrywall} disabled={deciding}
                  title="Jev reads each wall type's legend line. Over 85% = drywall, under 15% = not drywall, in between you decide.">
                  {deciding ? "Checking legend..." : "Decide drywall types"}
                </button>
              )}
              <button onClick={() => add(sec.kind)}><Icon name="plus" size={15} />{sec.add}</button>
            </div>
            {sec.kind === "linear" && decided && <p className="xs muted" role="status" style={{ padding: "8px 16px 0", margin: 0 }}>{decided}</p>}
            {list.length === 0 ? (
              <p className="small muted" style={{ padding: 16, margin: 0 }}>None yet.</p>
            ) : (
              <div className="table-wrap">
                <table className="edit-table">
                  <thead>
                    {sec.kind === "linear" ? (
                      <tr><th>Name</th><th>Tag</th><th>Drywall</th><th>Height</th><th>Sides</th><th>Layers</th><th>Board</th><th>Waste</th><th>Studs</th><th>Framing</th><th /></tr>
                    ) : sec.kind === "area" ? (
                      <tr><th>Name</th><th>Layers</th><th>Board</th><th>Waste</th><th /></tr>
                    ) : (
                      <tr><th>Name</th><th>Opening size</th><th>Schedule qty</th><th>Deduct from wall type</th><th /></tr>
                    )}
                  </thead>
                  <tbody>
                    {list.map((c) => (
                      <tr key={c.id}>
                        {nameCell(c)}
                        {sec.kind === "linear" && (<>
                          {tagCell(c)}
                          {drywallCell(c)}
                          <td>{num(c, "height_ft", "ft")}</td>
                          <td>
                            <select value={c.sides} aria-label="Sides" onChange={(e) => save(c.id, { sides: Number(e.target.value) })}>
                              <option value={1}>1 side</option><option value={2}>2 sides</option>
                            </select>
                          </td>
                          <td>{num(c, "layers", "", "1", 48)}</td>
                          <td><span className="row" style={{ gap: 4 }}>{num(c, "board_width_ft", "", "any", 44)}×{num(c, "board_length_ft", "ft", "any", 48)}</span></td>
                          <td>{num(c, "waste_pct", "%", "any", 52)}</td>
                          <td>{num(c, "stud_spacing_in", "in o.c.", "any", 52)}</td>
                          <td><input type="checkbox" checked={c.include_framing} aria-label="Include framing"
                            onChange={(e) => save(c.id, { include_framing: e.target.checked })} /></td>
                        </>)}
                        {sec.kind === "area" && (<>
                          <td>{num(c, "layers", "", "1", 48)}</td>
                          <td><span className="row" style={{ gap: 4 }}>{num(c, "board_width_ft", "", "any", 44)}×{num(c, "board_length_ft", "ft", "any", 48)}</span></td>
                          <td>{num(c, "waste_pct", "%", "any", 52)}</td>
                        </>)}
                        {sec.kind === "count" && (<>
                          <td><span className="row" style={{ gap: 4 }}>{num(c, "opening_width_ft", "", "any", 52)}×{num(c, "opening_height_ft", "ft", "any", 52)}</span></td>
                          <td>{num(c, "schedule_qty", "", "1", 56)}</td>
                          <td>
                            <select value={c.deduct_from_id || ""} style={{ maxWidth: 240 }} aria-label="Deduct from"
                              onChange={(e) => save(c.id, { deduct_from_id: e.target.value || null })}>
                              <option value="">Don&apos;t deduct</option>
                              {rows.filter((w) => w.kind === "linear").map((w) => (
                                <option key={w.id} value={w.id}>{w.name.slice(0, 50)}</option>
                              ))}
                            </select>
                          </td>
                        </>)}
                        {del(c)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        );
      })}
    </div>
  );
}
