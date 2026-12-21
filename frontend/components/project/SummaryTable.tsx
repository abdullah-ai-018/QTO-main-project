"use client";

import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import { api, downloadFile } from "@/lib/api";
import { TRADES } from "@/trades/registry";
import { formatFeet } from "@/lib/geometry";
import type { Project, ProjectSettings, Summary } from "@/lib/types";

const SETTINGS: { key: keyof ProjectSettings; label: string; unit: string }[] = [
  { key: "screws_per_sqft", label: "Screws", unit: "per SF of board" },
  { key: "tape_ft_per_1000_sqft", label: "Joint tape", unit: "LF per 1,000 SF" },
  { key: "mud_buckets_per_1000_sqft", label: "Joint compound", unit: "buckets per 1,000 SF" },
];

const n = (v: number, d = 0) => v.toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d });
const dash = <span className="faint">-</span>;

export default function SummaryTable({ project, onProjectChange }: {
  project: Project;
  onProjectChange: (p: Project) => void;
}) {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [settings, setSettings] = useState<ProjectSettings>(project.settings);
  const [error, setError] = useState("");
  const [exporting, setExporting] = useState<string | null>(null);

  const load = () => api<Summary>(`/projects/${project.id}/summary`).then(setSummary).catch((e) => setError(e.message));
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.id]);

  async function saveSetting(key: keyof ProjectSettings, value: number) {
    if (!Number.isFinite(value) || value < 0) return;
    const p = await api<Project>(`/projects/${project.id}`, { method: "PATCH", body: { settings: { [key]: value } } });
    onProjectChange(p);
    load();
  }

  async function exportAs(ext: "xlsx" | "csv" | "pdf", trade = "drywall") {
    setExporting(trade === "all" ? `all-${ext}` : ext);
    try {
      // trade=all puts every trade that has a takeoff into one file; drywall alone is the original download
      await downloadFile(`/projects/${project.id}/export.${ext}${trade === "drywall" ? "" : `?trade=${trade}`}`,
        trade === "all" ? `all_trades_takeoff.${ext}` : `${TRADES[trade]?.exportSlug ?? `${trade}_takeoff`}.${ext}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setExporting(null);
    }
  }

  if (!summary) return <p className="muted">{error || "Adding up quantities..."}</p>;
  const t = summary.totals;
  const measured = summary.rows.filter((r) => r.item_count || r.opening_qty);
  const missing = summary.rows.some((r) => r.missing_scale);

  return (
    <div className="stack" style={{ gap: 20 }}>
      <div className="stat-row">
        <div className="stat"><div className="v">{n(t.board_sheets)}</div><div className="l">Board sheets</div></div>
        <div className="stat"><div className="v">{n(t.board_sqft)}</div><div className="l">Board SF</div></div>
        <div className="stat"><div className="v">{n(t.studs)}</div><div className="l">Studs</div></div>
        <div className="stat"><div className="v">{n(t.track_lf)}</div><div className="l">Track LF</div></div>
        <div className="stat"><div className="v">{n(t.mud_buckets, 1)}</div><div className="l">Mud buckets</div></div>
      </div>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2 style={{ margin: 0 }}>Material list</h2>
            <div className="xs muted" style={{ marginTop: 2 }}>Waste included. Doors and windows are not taken off the wall board.</div>
          </div>
          <span className="spacer" />
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <button onClick={() => exportAs("pdf")} disabled={!!exporting} title="Plan pages with the takeoff drawn on them">
              <Icon name="download" size={15} />{exporting === "pdf" ? "Exporting..." : "Marked-up PDF"}
            </button>
            <button onClick={() => exportAs("csv")} disabled={!!exporting} title="One row per condition, for estimating software">
              <Icon name="download" size={15} />{exporting === "csv" ? "Exporting..." : "CSV"}
            </button>
            <button onClick={() => exportAs("xlsx", "all")} disabled={!!exporting}
              title="Every trade in one Excel file: a summary sheet plus one sheet per trade">
              <Icon name="download" size={15} />{exporting === "all-xlsx" ? "Exporting..." : "All trades (Excel)"}
            </button>
            <button className="primary" onClick={() => exportAs("xlsx")} disabled={!!exporting}>
              <Icon name="download" size={15} />{exporting === "xlsx" ? "Exporting..." : "Export to Excel"}
            </button>
          </div>
        </div>
        {error && <div className="error" style={{ padding: "0 16px" }}>{error}</div>}
        {missing && (
          <div className="small" style={{ padding: "10px 16px", background: "var(--warn-wash)", color: "var(--warn)", borderBottom: "1px solid var(--rule)" }}>
            Some items sit on sheets without a scale, so their lengths and areas are left out. Set the scale on those sheets.
          </div>
        )}
        {!measured.length ? (
          <div className="empty" style={{ border: "none", borderRadius: 0 }}>
            <h3>Nothing measured yet</h3>
            <p style={{ margin: 0 }}>Open a sheet and run Walls, Rooms or Doors, or draw by hand.</p>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="qty-table">
              <thead>
                <tr>
                  <th>Condition</th><th className="num">Measured</th><th className="num">Board SF</th>
                  <th className="num">Sheets</th><th className="num">Studs</th><th className="num">Track LF</th>
                  <th className="num">Screws</th><th className="num">Tape LF</th><th className="num">Mud</th>
                </tr>
              </thead>
              <tbody>
                {summary.rows.map((r) => (
                  <tr key={r.classification_id} className={!r.item_count && !r.opening_qty ? "dim" : ""}>
                    <td className="cond">
                      <div className="row">
                        <span className="swatch" style={{ background: r.color }} />
                        <span>{r.name}</span>
                        {r.missing_scale && <span className="badge bad" title="Some items are on sheets without a scale">No scale</span>}
                      </div>
                    </td>
                    <td className="num">
                      {!r.item_count && !r.opening_qty ? dash : r.kind === "linear" ? `${formatFeet(r.quantity)} LF` : `${n(r.quantity, r.kind === "count" ? 0 : 1)} ${r.unit}`}
                      {!r.item_count && !!r.opening_qty && <div className="sub">from schedule</div>}
                    </td>
                    <td className="num">
                      {r.board_sqft ? n(r.board_sqft) : dash}
                    </td>
                    <td className="num">{r.board_sheets ? <>{n(r.board_sheets)}<div className="sub">{r.board_size}</div></> : dash}</td>
                    <td className="num">{r.studs ? n(r.studs) : dash}</td>
                    <td className="num">{r.track_lf ? n(r.track_lf) : dash}</td>
                    <td className="num">{r.screws ? n(r.screws) : dash}</td>
                    <td className="num">{r.tape_lf ? n(r.tape_lf) : dash}</td>
                    <td className="num">{r.mud_buckets ? n(r.mud_buckets, 1) : dash}</td>
                  </tr>
                ))}
                <tr className="total">
                  <td>Total</td><td></td>
                  <td className="num">{n(t.board_sqft)}</td><td className="num">{n(t.board_sheets)}</td>
                  <td className="num">{n(t.studs)}</td><td className="num">{n(t.track_lf)}</td>
                  <td className="num">{n(t.screws)}</td><td className="num">{n(t.tape_lf)}</td>
                  <td className="num">{n(t.mud_buckets, 1)}</td>
                </tr>
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2 style={{ margin: 0 }}>Finishing rates</h2>
            <div className="xs muted" style={{ marginTop: 2 }}>Common starting points. Set them to how your company estimates.</div>
          </div>
        </div>
        <div className="panel-body rules">
          {SETTINGS.map(({ key, label, unit }) => (
            <label key={key} className="field">
              {label}
              <span className="unit-input">
                <input type="number" step="any" min={0} style={{ width: 96 }} value={settings[key] ?? ""}
                  onChange={(e) => setSettings({ ...settings, [key]: e.target.valueAsNumber })}
                  onBlur={(e) => saveSetting(key, e.target.valueAsNumber)} />
                <span>{unit}</span>
              </span>
            </label>
          ))}
        </div>
      </section>
    </div>
  );
}
