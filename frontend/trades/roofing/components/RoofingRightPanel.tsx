"use client";

import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import { SCALE_PRESETS } from "@/lib/geometry";
import type { Classification, Sheet, TakeoffItem } from "@/lib/types";
import { roofingApi } from "../lib/roofingApi";
import type {
  RoofingAssembly,
  RoofingCalculation,
  RoofingConditionType,
  RoofingItemConfig,
  RoofingLevel,
  RoofingMarkingProposal,
  RoofingReviewIssue,
  RoofingRuleProfile,
  RoofingSheetMeta,
} from "../lib/types";

export type RoofingRightTab = "takeoff" | "conditions" | "tree";

const ROOF_PAGE_CATEGORIES = [
  "Roof Plan",
  "Roof Framing Plan",
  "Roof Demolition Plan",
  "Roof Assembly Schedule",
  "Roof Detail",
  "Building Section",
  "Building Elevation",
  "Roof Drainage Plan",
  "Roofing Specification",
  "General Architectural Plan",
  "Other / Unknown",
];

interface Props {
  open: boolean;
  tab: RoofingRightTab;
  onTab: (t: RoofingRightTab) => void;
  sheet: Sheet | null;
  sheetMeta: RoofingSheetMeta | null;
  locked: boolean;
  items: TakeoffItem[];
  classes: Classification[];
  conditionTypes: RoofingConditionType[];
  pitchOptions: string[];
  scopes: string[];
  levels: RoofingLevel[];
  assemblies: RoofingAssembly[];
  itemConfigs: RoofingItemConfig[];
  calculations: RoofingCalculation[];
  openIssues: RoofingReviewIssue[];
  ruleProfile: RoofingRuleProfile | null;
  selectedId: string | null;
  analyzing: boolean;
  interpreting: boolean;
  markingProposal: RoofingMarkingProposal | null;
  onVerifyScale: () => void;
  onPresetScale: (label: string) => void;
  onCalibrate: () => void;
  onAnalyzeSheet: () => void;
  onInterpretSelected: (it: TakeoffItem) => void;
  onApplyProposal: (it: TakeoffItem, prop: RoofingMarkingProposal) => Promise<void>;
  onDismissProposal?: () => void;
  onOpenConfirmManager: () => void;
  onOpenBoq: () => void;
  onRecalculate: () => Promise<void>;
  onRefreshWorkspace: () => Promise<void>;
  onError: (msg: string) => void;
  conditionsNode: React.ReactNode;
  treeNode: React.ReactNode;
}

export default function RoofingRightPanel({
  open,
  tab,
  onTab,
  sheet,
  sheetMeta,
  locked,
  items,
  classes,
  conditionTypes,
  pitchOptions,
  scopes,
  levels,
  assemblies,
  itemConfigs,
  calculations,
  openIssues,
  ruleProfile,
  selectedId,
  analyzing,
  interpreting,
  markingProposal,
  onVerifyScale,
  onPresetScale,
  onCalibrate,
  onAnalyzeSheet,
  onInterpretSelected,
  onApplyProposal,
  onDismissProposal,
  onOpenConfirmManager,
  onOpenBoq,
  onRecalculate,
  onRefreshWorkspace,
  onError,
  conditionsNode,
  treeNode,
}: Props) {
  const sel = items.find((i) => i.id === selectedId) || null;
  const selClass = sel ? classes.find((c) => c.id === sel.classification_id) : null;
  const selCfg = sel ? itemConfigs.find((c) => c.item_id === sel.id) || null : null;
  const selCalcs = sel ? calculations.filter((c) => c.item_id === sel.id) : [];

  const [busy, setBusy] = useState(false);
  const [condType, setCondType] = useState("");
  const [levelId, setLevelId] = useState("");
  const [assemblyId, setAssemblyId] = useState("");
  const [scope, setScope] = useState<"new" | "demo" | "existing_to_remain">("new");
  const [pitch, setPitch] = useState("");
  const [secondaryPitch, setSecondaryPitch] = useState("");
  const [valleyAngleDeg, setValleyAngleDeg] = useState("");
  const [parapetHt, setParapetHt] = useState("");
  const [overhangW, setOverhangW] = useState("");
  const [downspoutHt, setDownspoutHt] = useState("");
  const [iceWaterIn, setIceWaterIn] = useState("");
  const [wastePct, setWastePct] = useState("");
  const [wasteConfirmed, setWasteConfirmed] = useState(false);

  useEffect(() => {
    setCondType(selCfg?.condition_type || selClass?.tag || "");
    setLevelId(selCfg?.level_id || "");
    setAssemblyId(selCfg?.assembly_id || "");
    setScope(selCfg?.scope || "new");
    setPitch(selCfg?.pitch || "");
    setSecondaryPitch(selCfg?.secondary_pitch || "");
    setValleyAngleDeg(selCfg?.valley_angle_deg != null ? String(selCfg.valley_angle_deg) : "");
    setParapetHt(selCfg?.parapet_height_ft != null ? String(selCfg.parapet_height_ft) : "");
    setOverhangW(selCfg?.overhang_width_ft != null ? String(selCfg.overhang_width_ft) : "");
    setDownspoutHt(selCfg?.downspout_height_ft != null ? String(selCfg.downspout_height_ft) : "");
    setIceWaterIn(selCfg?.ice_water_width_in != null ? String(selCfg.ice_water_width_in) : "");
    setWastePct(selCfg?.waste_pct_override != null ? String(selCfg.waste_pct_override) : "");
    setWasteConfirmed(Boolean(selCfg?.waste_confirmed));
  }, [sel?.id, selCfg, selClass?.tag]);

  const hasScale = !!sheet?.pixels_per_foot;
  const verifiedScale = !!sheet?.scale_verified && hasScale;
  const isLockedApproved = selCfg?.approval_status === "approved";

  async function saveItemConfig(e: React.FormEvent) {
    e.preventDefault();
    if (!sel) return;
    setBusy(true);
    try {
      await roofingApi.updateItemConfig(sel.id, {
        condition_type: condType || undefined,
        level_id: levelId || null,
        assembly_id: assemblyId || null,
        scope,
        pitch: pitch || null,
        secondary_pitch: secondaryPitch || null,
        valley_angle_deg: valleyAngleDeg !== "" ? Number(valleyAngleDeg) : null,
        parapet_height_ft: parapetHt !== "" ? Number(parapetHt) : null,
        overhang_width_ft: overhangW !== "" ? Number(overhangW) : null,
        downspout_height_ft: downspoutHt !== "" ? Number(downspoutHt) : null,
        ice_water_width_in: iceWaterIn !== "" ? Number(iceWaterIn) : null,
        waste_pct_override: wastePct !== "" ? Number(wastePct) : null,
        waste_confirmed: wasteConfirmed,
      });
      await onRefreshWorkspace();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function itemAction(action: "approve" | "unlock" | "reject") {
    if (!sel) return;
    setBusy(true);
    try {
      if (action === "approve") await roofingApi.approveItem(sel.id);
      else if (action === "unlock") await roofingApi.unlockItem(sel.id);
      else await roofingApi.rejectItem(sel.id, "Rejected by estimator");
      await onRefreshWorkspace();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function updateSheetMetaField(patch: Partial<RoofingSheetMeta>) {
    if (!sheet) return;
    setBusy(true);
    try {
      await roofingApi.updateSheetMeta(sheet.id, patch);
      await onRefreshWorkspace();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <aside className={`rp side ${open ? "" : "shut"}`} aria-label="Roofing takeoff panel" aria-hidden={!open}>
      <div className="rp-tabs" role="tablist">
        <button type="button" role="tab" aria-selected={tab === "takeoff"} className={tab === "takeoff" ? "on" : ""} onClick={() => onTab("takeoff")}>
          Takeoff
        </button>
        <button type="button" role="tab" aria-selected={tab === "conditions"} className={tab === "conditions" ? "on" : ""} onClick={() => onTab("conditions")}>
          Conditions
        </button>
        <button type="button" role="tab" aria-selected={tab === "tree"} className={tab === "tree" ? "on" : ""} onClick={() => onTab("tree")}>
          Tree
        </button>
      </div>

      <div className="rp-body side-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        {tab === "takeoff" && (
          <>
            <section className="rp-card">
              <div className="rp-head">
                <h3>Roofing Controls</h3>
                <span className={`rf-badge ${(ruleProfile?.pending_confirmations || 0) > 0 ? "pending" : "approved"}`}>
                  Rules v{ruleProfile?.version ?? 1} · {ruleProfile?.pending_confirmations ?? 0} pending
                </span>
              </div>
              <div className="rf-btn-row">
                <button type="button" className="rp-primary" onClick={onOpenConfirmManager}>
                  Confirmations ({(ruleProfile?.pending_confirmations || 0) + openIssues.length})
                </button>
                <button type="button" className="rp-ghost" onClick={onOpenBoq}>
                  BOQ &amp; Excel
                </button>
                <button type="button" className="rp-ghost" disabled={analyzing || locked} onClick={onAnalyzeSheet}>
                  {analyzing ? "Analyzing…" : "Run AI Sheet"}
                </button>
                <button type="button" className="rp-ghost" disabled={busy || locked} onClick={() => void onRecalculate()}>
                  Recalc
                </button>
              </div>
            </section>

            <section className="rp-card">
              <div className="rp-head">
                <h3>Scale</h3>
                <span className={`rp-badge ${verifiedScale ? "ok" : "todo"}`}>
                  {verifiedScale ? "Verified" : hasScale ? "Not verified" : "Not set"}
                </span>
              </div>
              <p className="rp-muted" style={{ margin: 0 }}>
                {hasScale
                  ? `${sheet?.scale_text || "Custom"} (${sheet?.pixels_per_foot?.toFixed(2)} px/ft)`
                  : "No scale set on this plan."}
              </p>
              {hasScale && !verifiedScale && (
                <button type="button" className="rp-primary rp-wide" disabled={locked} onClick={onVerifyScale}>
                  Yes, this scale is correct
                </button>
              )}
              <div className="rp-two">
                <button type="button" className="rp-ghost" disabled={locked} onClick={onCalibrate}>
                  <Icon name="calibrate" size={14} /> Calibrate (2 pts)
                </button>
                <label className="rp-select">
                  <select aria-label="Pick from scale" value="" disabled={locked} onChange={(e) => e.target.value && onPresetScale(e.target.value)}>
                    <option value="">Pick from Scale</option>
                    {SCALE_PRESETS.map((p) => <option key={p.label} value={p.label}>{p.label}</option>)}
                  </select>
                </label>
              </div>
            </section>

            {sel ? (
              <section className="rp-card">
                <div className="rp-head">
                  <h3>Selected: {selClass?.name || sel.kind}</h3>
                  <span className={`rf-badge ${selCfg?.approval_status || "pending"}`}>
                    {selCfg?.approval_status || "pending"}
                  </span>
                </div>

                <div className="rf-btn-row">
                  <button
                    type="button"
                    className="rp-ghost"
                    disabled={interpreting || isLockedApproved}
                    onClick={() => onInterpretSelected(sel)}
                  >
                    <Icon name="sparkle" size={13} /> {interpreting ? "Interpreting…" : "AI Interpret Marking"}
                  </button>
                  {isLockedApproved ? (
                    <button type="button" className="rp-ghost" disabled={busy} onClick={() => void itemAction("unlock")}>
                      Unlock to Edit
                    </button>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="rp-primary"
                        disabled={busy || selCalcs.some((c) => c.calc_status === "pending")}
                        onClick={() => void itemAction("approve")}
                      >
                        Approve
                      </button>
                      <button type="button" className="rp-ghost" disabled={busy} onClick={() => void itemAction("reject")}>
                        Reject
                      </button>
                    </>
                  )}
                </div>

                {markingProposal && (
                  <div className="rf-card" style={{ borderColor: "#fce011" }}>
                    <div className="rf-card-head">
                      <span>AI Proposal: {markingProposal.component}</span>
                      <span>{Math.round(markingProposal.confidence * 100)}%</span>
                    </div>
                    <p className="xs muted" style={{ margin: 0 }}>{markingProposal.reason}</p>
                    {(markingProposal.source_sheet || markingProposal.bbox) && (
                      <p className="xs muted" style={{ margin: 0 }}>
                        Source: {markingProposal.source_sheet || "Sheet"} (p.{markingProposal.page_number ?? "?"})
                        {markingProposal.bbox ? ` · box [${markingProposal.bbox.map((v) => Math.round(v)).join(", ")}]` : ""}
                      </p>
                    )}
                    {markingProposal.missing_inputs && markingProposal.missing_inputs.length > 0 && (
                      <p className="xs" style={{ margin: 0, color: "#fbbf24" }}>
                        Missing inputs: {markingProposal.missing_inputs.join(", ")}
                      </p>
                    )}
                    {markingProposal.ai_error && (
                      <p className="xs" style={{ margin: 0, color: "#f87171" }}>
                        AI Status ({markingProposal.ai_status}): {markingProposal.ai_error}
                      </p>
                    )}
                    <div className="rf-btn-row">
                      <button
                        type="button"
                        className="primary small"
                        disabled={isLockedApproved}
                        onClick={() => void onApplyProposal(sel, markingProposal)}
                      >
                        Apply Proposal
                      </button>
                      {onDismissProposal && (
                        <button type="button" className="small" onClick={onDismissProposal}>
                          Dismiss
                        </button>
                      )}
                    </div>
                  </div>
                )}

                <form onSubmit={saveItemConfig} style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  <div className="rf-field">
                    <label>Roofing Condition Type</label>
                    <select value={condType} disabled={isLockedApproved} onChange={(e) => setCondType(e.target.value)} aria-label="Item condition type">
                      <option value="">(Infer from condition)</option>
                      {conditionTypes.map((ct) => (
                        <option key={ct.key} value={ct.key}>{ct.label} ({ct.unit})</option>
                      ))}
                    </select>
                  </div>

                  <div className="rf-grid2">
                    <div className="rf-field">
                      <label>Roof Level</label>
                      <select value={levelId} disabled={isLockedApproved} onChange={(e) => setLevelId(e.target.value)} aria-label="Roof level">
                        <option value="">Unassigned Level</option>
                        {levels.map((lv) => <option key={lv.id} value={lv.id}>{lv.code ? `${lv.code} · ` : ""}{lv.name}</option>)}
                      </select>
                    </div>
                    <div className="rf-field">
                      <label>Scope</label>
                      <select value={scope} disabled={isLockedApproved} onChange={(e) => setScope(e.target.value as "new" | "demo" | "existing_to_remain")} aria-label="Work scope">
                        {scopes.map((sc) => <option key={sc} value={sc}>{sc}</option>)}
                      </select>
                    </div>
                  </div>

                  <div className="rf-field">
                    <label>Roof Assembly</label>
                    <select value={assemblyId} disabled={isLockedApproved} onChange={(e) => setAssemblyId(e.target.value)} aria-label="Roof assembly">
                      <option value="">(No assembly / single component)</option>
                      {assemblies.map((a) => (
                        <option key={a.id} value={a.id}>{a.code} · {a.name} {a.verified ? "" : "(Unverified)"}</option>
                      ))}
                    </select>
                  </div>

                  <div className="rf-grid2">
                    <div className="rf-field">
                      <label>Pitch (Slope)</label>
                      <select value={pitch} disabled={isLockedApproved} onChange={(e) => setPitch(e.target.value)} aria-label="Roof pitch">
                        <option value="">(Missing / Unset)</option>
                        {pitchOptions.map((p) => <option key={p} value={p}>{p}</option>)}
                      </select>
                    </div>
                    <div className="rf-field">
                      <label>Confirmed Waste %</label>
                      <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
                        <input
                          type="number"
                          step="0.1"
                          value={wastePct}
                          disabled={isLockedApproved}
                          onChange={(e) => setWastePct(e.target.value)}
                          placeholder="Pending"
                          aria-label="Waste percent"
                        />
                        <input
                          type="checkbox"
                          checked={wasteConfirmed}
                          disabled={isLockedApproved}
                          onChange={(e) => setWasteConfirmed(e.target.checked)}
                          title="Confirm waste percentage"
                          aria-label="Confirm waste"
                          style={{ width: "auto" }}
                        />
                      </div>
                    </div>
                  </div>

                  <div className="rf-grid2">
                    <div className="rf-field">
                      <label>Parapet Ht (ft)</label>
                      <input type="number" step="0.1" value={parapetHt} disabled={isLockedApproved} onChange={(e) => setParapetHt(e.target.value)} placeholder="e.g. 3.5" />
                    </div>
                    <div className="rf-field">
                      <label>Overhang Width (ft)</label>
                      <input type="number" step="0.1" value={overhangW} disabled={isLockedApproved} onChange={(e) => setOverhangW(e.target.value)} placeholder="e.g. 2.0" />
                    </div>
                    <div className="rf-field">
                      <label>Downspout Ht (ft)</label>
                      <input type="number" step="0.1" value={downspoutHt} disabled={isLockedApproved} onChange={(e) => setDownspoutHt(e.target.value)} placeholder="e.g. 20" />
                    </div>
                    <div className="rf-field">
                      <label>Ice &amp; Water Width (in)</label>
                      <input type="number" step="1" value={iceWaterIn} disabled={isLockedApproved} onChange={(e) => setIceWaterIn(e.target.value)} placeholder="e.g. 6 or 36" />
                    </div>
                    {(condType === "valley" || selCfg?.edge_role === "valley") && (
                      <>
                        <div className="rf-field">
                          <label>Adjacent Pitch (Valley)</label>
                          <select value={secondaryPitch} disabled={isLockedApproved} onChange={(e) => setSecondaryPitch(e.target.value)} aria-label="Secondary valley pitch">
                            <option value="">Equal Pitch</option>
                            {pitchOptions.map((p) => <option key={p} value={p}>{p}</option>)}
                          </select>
                        </div>
                        <div className="rf-field">
                          <label>Plan Angle (deg)</label>
                          <input type="number" step="1" value={valleyAngleDeg} disabled={isLockedApproved} onChange={(e) => setValleyAngleDeg(e.target.value)} placeholder="90" aria-label="Valley angle degrees" />
                        </div>
                      </>
                    )}
                  </div>

                  {!isLockedApproved && (
                    <button type="submit" className="primary small" disabled={busy}>
                      Save &amp; Recalculate Item
                    </button>
                  )}
                </form>

                <div className="rf-calc-box">
                  <strong style={{ fontSize: 11 }}>Calculation Breakdown ({selCalcs.length})</strong>
                  {selCalcs.map((c) => (
                    <div key={c.id} className="rf-card" style={{ padding: 7 }}>
                      <div className="rf-card-head">
                        <span>{c.material_name} ({c.component_key})</span>
                        <span className={`rf-badge ${c.calc_status}`}>{c.calc_status}</span>
                      </div>
                      <div>
                        <strong>{c.total_quantity != null ? `${c.total_quantity.toFixed(2)} ${c.unit}` : "PENDING INPUTS"}</strong>
                        {c.order_quantity != null && (
                          <span className="xs muted"> · Order: {c.order_quantity} {c.packaging_unit}</span>
                        )}
                      </div>
                      <div className="rf-formula">{c.formula}</div>
                      {c.pending_reasons.length > 0 && (
                        <div className="xs" style={{ color: "#fbbf24" }}>
                          Pending: {c.pending_reasons.join(", ")}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            ) : (
              <section className="rp-card">
                <h3>Selected Piece</h3>
                <p className="rp-muted" style={{ margin: 0 }}>
                  Click any drawn roof plane, edge, parapet, or penetration to configure pitch, assembly, waste, and approve quantities.
                </p>
              </section>
            )}

            {openIssues.length > 0 && (
              <section className="rp-card">
                <div className="rp-head">
                  <h3>Open Review Issues ({openIssues.length})</h3>
                  <button type="button" className="rp-ghost" onClick={onOpenConfirmManager}>Manage</button>
                </div>
                {openIssues.slice(0, 4).map((iss) => (
                  <div key={iss.id} style={{ borderTop: "1px solid var(--border, #2a3241)", paddingTop: 5 }}>
                    <span className={`rf-badge ${iss.severity}`}>{iss.issue_type}</span>
                    <div style={{ fontWeight: 600, marginTop: 2 }}>{iss.title}</div>
                    <div className="xs muted">{iss.required_action}</div>
                  </div>
                ))}
                {openIssues.length > 4 && (
                  <button type="button" className="rp-ghost" style={{ width: "100%", marginTop: 4 }} onClick={onOpenConfirmManager}>
                    View all {openIssues.length} issues →
                  </button>
                )}
              </section>
            )}
          </>
        )}

        {tab === "conditions" && (
          <>
            {sheetMeta && (
              <section className="rp-card">
                <div className="rp-card-head">
                  <span>Sheet Classification ({sheetMeta.drawing_number || "Sheet"})</span>
                  <span className={`rf-badge ${sheetMeta.review_status === "corrected" ? "approved" : "pending"}`}>
                    {sheetMeta.review_status}
                  </span>
                </div>
                <div className="rf-field">
                  <label>Category</label>
                  <select
                    value={sheetMeta.detected_page_type}
                    disabled={busy}
                    onChange={(e) => void updateSheetMetaField({ detected_page_type: e.target.value, review_status: "corrected" })}
                  >
                    {ROOF_PAGE_CATEGORIES.map((cat) => <option key={cat} value={cat}>{cat}</option>)}
                  </select>
                </div>
                <div className="rf-grid2">
                  <div className="rf-field">
                    <label>Sheet System</label>
                    <select
                      value={sheetMeta.roof_system || ""}
                      disabled={busy}
                      onChange={(e) => void updateSheetMetaField({ roof_system: e.target.value || null })}
                    >
                      <option value="">Unknown</option>
                      <option value="pitched">Pitched</option>
                      <option value="flat">Flat / Low-Slope</option>
                      <option value="mixed">Mixed</option>
                    </select>
                  </div>
                  <div className="rf-field">
                    <label>Sheet Default Pitch</label>
                    <select
                      value={sheetMeta.default_pitch || ""}
                      disabled={busy}
                      onChange={(e) => void updateSheetMetaField({ default_pitch: e.target.value || null })}
                    >
                      <option value="">Unset</option>
                      {pitchOptions.map((p) => <option key={p} value={p}>{p}</option>)}
                    </select>
                  </div>
                </div>
              </section>
            )}
            {conditionsNode}
          </>
        )}

        {tab === "tree" && treeNode}
      </div>
    </aside>
  );
}
