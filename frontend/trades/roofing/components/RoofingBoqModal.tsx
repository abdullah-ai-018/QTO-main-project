"use client";

import { useEffect, useMemo, useState } from "react";
import Icon from "@/components/layout/Icon";
import { roofingApi } from "../lib/roofingApi";
import type { RoofingBoqResponse } from "../lib/types";

const CATEGORIES = [
  "all",
  "Pitched Roof",
  "Flat / Low-Slope Roof",
  "Roof Accessories",
  "Flashing and Edge Metal",
  "Insulation and Cover Board",
  "Demolition and Disposal",
];

interface Props {
  projectId: string;
  onClose: () => void;
  onError: (msg: string) => void;
}

export default function RoofingBoqModal({ projectId, onClose, onError }: Props) {
  const [boq, setBoq] = useState<RoofingBoqResponse | null>(null);
  const [category, setCategory] = useState("all");
  const [scope, setScope] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [view, setView] = useState<"lines" | "materials" | "groups" | "pending">("lines");

  useEffect(() => {
    roofingApi.boq(projectId).then(setBoq).catch((e) => onError((e as Error).message));
  }, [projectId, onError]);

  const filteredLines = useMemo(() => {
    if (!boq) return [];
    return boq.lines.filter((ln) => {
      if (category !== "all" && ln.category !== category) return false;
      if (scope !== "all" && ln.scope !== scope) return false;
      if (statusFilter !== "all" && ln.calc_status !== statusFilter) return false;
      return true;
    });
  }, [boq, category, scope, statusFilter]);

  async function handleExport(fmt: "xlsx" | "csv") {
    try {
      await roofingApi.exportBoq(projectId, fmt);
    } catch (e) {
      onError((e as Error).message);
    }
  }

  return (
    <div className="rf-modal-backdrop" role="dialog" aria-modal="true" aria-label="Roofing Bill of Quantities" onClick={onClose}>
      <div className="rf-modal" onClick={(e) => e.stopPropagation()}>
        <div className="rf-modal-head">
          <div>
            <strong>Roofing BOQ &amp; 9-Sheet Excel Export</strong>
            <div className="xs muted">
              Rule Profile v{boq?.project.rule_version ?? 1} · Final Approved Totals strictly exclude Pending &amp; Existing-to-Remain items
            </div>
          </div>
          <div className="rf-btn-row">
            <button type="button" className="primary small" onClick={() => void handleExport("xlsx")}>
              <Icon name="excel" size={14} /> Export 9-Sheet Excel
            </button>
            <button type="button" className="small" onClick={() => void handleExport("csv")}>
              Export CSV
            </button>
            <button type="button" className="ghost icon small" onClick={onClose} aria-label="Close">
              <Icon name="close" size={16} />
            </button>
          </div>
        </div>

        <div className="rf-modal-tabs">
          <button type="button" className={view === "lines" ? "on" : ""} onClick={() => setView("lines")}>
            BOQ Lines ({boq?.lines.length ?? 0})
          </button>
          <button type="button" className={view === "materials" ? "on" : ""} onClick={() => setView("materials")}>
            Material Breakdown ({boq?.material_breakdown.length ?? 0})
          </button>
          <button type="button" className={view === "groups" ? "on" : ""} onClick={() => setView("groups")}>
            Grouped Summary
          </button>
          <button type="button" className={view === "pending" ? "on" : ""} onClick={() => setView("pending")}>
            Pending Blockers ({boq?.pending_items.length ?? 0})
          </button>
        </div>

        <div className="rf-modal-body">
          {boq && (
            <>
              <div className="rf-kpi-grid">
                <div className="rf-kpi">
                  <span className="xs muted">Approved Items</span>
                  <b>{boq.summary.approved_items} / {boq.summary.total_items}</b>
                </div>
                <div className="rf-kpi">
                  <span className="xs muted">Pending Lines (Excluded)</span>
                  <b style={{ color: boq.summary.pending_boq_lines > 0 ? "#fbbf24" : "inherit" }}>
                    {boq.summary.pending_boq_lines}
                  </b>
                </div>
                <div className="rf-kpi">
                  <span className="xs muted">Unconfirmed Rules</span>
                  <b>{boq.summary.unconfirmed_rules_count}</b>
                </div>
                <div className="rf-kpi">
                  <span className="xs muted">Final Approved Totals</span>
                  <b>
                    {Object.entries(boq.summary.final_approved_totals)
                      .map(([u, v]) => `${v.toLocaleString()} ${u}`)
                      .join(" · ") || "0 (None Confirmed)"}
                  </b>
                </div>
              </div>

              {view === "lines" && (
                <>
                  <div className="rf-btn-row">
                    <select value={category} onChange={(e) => setCategory(e.target.value)} aria-label="Filter BOQ category">
                      {CATEGORIES.map((c) => <option key={c} value={c}>{c === "all" ? "All Categories" : c}</option>)}
                    </select>
                    <select value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Filter BOQ scope">
                      <option value="all">All Scopes</option>
                      <option value="new">New</option>
                      <option value="demo">Demo</option>
                      <option value="existing_to_remain">Existing to Remain</option>
                    </select>
                    <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} aria-label="Filter BOQ status">
                      <option value="all">All Statuses</option>
                      <option value="approved">Approved</option>
                      <option value="confirmed">Confirmed</option>
                      <option value="pending">Pending</option>
                    </select>
                  </div>

                  <div className="rf-table-wrap">
                    <table className="rf-table">
                      <thead>
                        <tr>
                          <th>Sheet / Level</th>
                          <th>Category / Plane</th>
                          <th>Material</th>
                          <th>Scope</th>
                          <th>Measured</th>
                          <th>Adjusted</th>
                          <th>Waste %</th>
                          <th>Total Qty</th>
                          <th>Order Qty</th>
                          <th>Status / Blockers</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredLines.map((ln) => (
                          <tr key={ln.calc_id}>
                            <td>
                              <strong>{ln.sheet_number}</strong>
                              <div className="xs muted">{ln.level_name}</div>
                            </td>
                            <td>
                              <div>{ln.roof_plane_label}</div>
                              <div className="xs muted">{ln.category}</div>
                            </td>
                            <td>{ln.material_name}</td>
                            <td>{ln.scope}</td>
                            <td>{ln.net_quantity != null ? `${ln.net_quantity.toFixed(1)} ${ln.unit}` : "PENDING"}</td>
                            <td>
                              {ln.surface_quantity != null ? `${ln.surface_quantity.toFixed(1)}` : "PENDING"}
                              {ln.slope_factor > 1 ? ` (×${ln.slope_factor})` : ""}
                            </td>
                            <td>{ln.waste_pct != null ? `${ln.waste_pct}%` : "Pending"}</td>
                            <td><strong>{ln.total_quantity != null ? `${ln.total_quantity.toFixed(1)} ${ln.unit}` : "PENDING"}</strong></td>
                            <td>
                              {ln.is_existing_to_remain
                                ? "Excluded (E.T.R.)"
                                : ln.order_quantity != null
                                  ? `${ln.order_quantity} ${ln.packaging_unit}`
                                  : "Pending coverage"}
                            </td>
                            <td>
                              <span className={`rf-badge ${ln.calc_status}`}>{ln.calc_status}</span>
                              {ln.pending_reasons.length > 0 && (
                                <div className="xs muted">{ln.pending_reasons.join(", ")}</div>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}

              {view === "materials" && (
                <div className="rf-table-wrap">
                  <table className="rf-table">
                    <thead>
                      <tr>
                        <th>Category</th>
                        <th>Material</th>
                        <th>Product</th>
                        <th>Total Qty</th>
                        <th>Coverage</th>
                        <th>Order Qty</th>
                        <th>Blockers</th>
                      </tr>
                    </thead>
                    <tbody>
                      {boq.material_breakdown.map((mb, idx) => (
                        <tr key={idx}>
                          <td>{mb.category}</td>
                          <td><strong>{mb.material_name}</strong> ({mb.scope})</td>
                          <td>{mb.product_name}</td>
                          <td>{mb.total_quantity != null ? `${mb.total_quantity.toFixed(1)} ${mb.unit}` : "PENDING"}</td>
                          <td>{mb.coverage_per_unit ? `${mb.coverage_per_unit} ${mb.unit}/${mb.packaging_unit}` : "Unverified"}</td>
                          <td><strong>{mb.order_quantity != null ? `${mb.order_quantity} ${mb.packaging_unit}` : "PENDING"}</strong></td>
                          <td>{mb.pending_reasons.join(", ") || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {view === "groups" && (
                <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  {(
                    [
                      ["By Category", boq.groups.by_category],
                      ["By Roof Level", boq.groups.by_level],
                      ["By Roof Plane / Edge", boq.groups.by_plane || []],
                      ["By Assembly", boq.groups.by_assembly || []],
                      ["By Scope", boq.groups.by_scope],
                    ] as const
                  ).map(([heading, rows]) => (
                    <div key={heading} className="rf-table-wrap">
                      <div style={{ fontWeight: 600, fontSize: 12, padding: "4px 6px" }}>{heading}</div>
                      <table className="rf-table">
                        <thead>
                          <tr>
                            <th>Group</th>
                            <th>Lines</th>
                            <th>Pending</th>
                            <th>Approved</th>
                            <th>Confirmed Totals</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((g, i) => (
                            <tr key={`${heading}-${i}`}>
                              <td><strong>{g.group}</strong></td>
                              <td>{g.line_count}</td>
                              <td>{g.pending_count}</td>
                              <td>{g.approved_count}</td>
                              <td>{Object.entries(g.totals_by_unit).map(([u, v]) => `${v.toFixed(1)} ${u}`).join(", ") || "0"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ))}
                </div>
              )}

              {view === "pending" && (
                <div className="rf-table-wrap">
                  <table className="rf-table">
                    <thead>
                      <tr>
                        <th>Sheet</th>
                        <th>Item</th>
                        <th>Status</th>
                        <th>Pending Blockers</th>
                        <th>Missing Inputs</th>
                      </tr>
                    </thead>
                    <tbody>
                      {boq.pending_items.map((p) => (
                        <tr key={p.calc_id}>
                          <td>{p.sheet_number}</td>
                          <td><strong>{p.roof_plane_label}</strong> · {p.material_name}</td>
                          <td><span className="rf-badge pending">{p.calc_status}</span></td>
                          <td>{p.pending_reasons.join(", ")}</td>
                          <td>{p.missing_inputs.join(", ") || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
