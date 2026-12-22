"use client";

import { useEffect, useMemo, useState } from "react";
import Icon from "@/components/layout/Icon";
import { formatQty, SCALE_PRESETS } from "@/lib/geometry";
import { getTradeStudioConfig, ROOF_PITCH_PRESETS } from "@/lib/trades";
import {
  ROOF_PAGE_CATEGORIES,
  type Classification,
  type RoofAiStatus,
  type RoofAssembly,
  type RoofCalculationResult,
  type RoofLevel,
  type RoofMarkingInterpret,
  type RoofPageCategory,
  type RoofPageDetail,
  type RoofReviewIssue,
  type Sheet,
  type TakeoffItem,
  type Trade,
  type WallWorkflow,
} from "@/lib/types";

const ROOF_EDGE_ROLES = ["", "eave", "rake", "ridge", "hip", "valley", "parapet", "flashing"] as const;

export type RightTab = "takeoff" | "walls";
type AutoPreset = "walls" | "rooms" | "both";

const AUTO_PRESETS: { id: AutoPreset; label: string; hint: string }[] = [
  { id: "walls", label: "Walls (wall tags)", hint: "Find the printed wall tags of this plan and mark them" },
  { id: "rooms", label: "Rooms (floor areas)", hint: "Find the closed rooms and offer them as floor areas" },
  { id: "both", label: "Walls and rooms", hint: "Both: wall tags first, then the rooms" },
];

/**
 * The right panel of the viewer, in two sections. Takeoff: what the analysis found, the scale, the automatic takeoff and the
 * quantities of this plan, then the wall types list. Walls: the floor plans with every wall traced on them, its materials and
 * the floor total, and the details of the selected wall.
 */
export default function RightPanel({ trade = "drywall", open, tab, onTab, sheet, workflow, locked, items, classes, hidden, onShow, selectedId,
  onRescan, onFindRooms, onVerifyScale, onPresetScale, onCalibrate, onMaterials, onHeights, onDouble, onDelete, legendTree, floorsTree,
  roofDetail, onUpdateRoofClass, onRetryRoofOcr, onUpdatePagePitch, onUpdateItemPitch, onApproveRoofItem, onUnlockRoofItem, onOpenRoofPage, activeClassId, onSelectClass,
  roofLevels, roofAssemblies, roofCalcs, roofIssues, roofAiStatus, roofSuggestion,
  onApplyRoofSuggestion, onDismissRoofSuggestion, onPatchRoofItem, onRejectRoofItem, onRecalculateRoof, onResolveRoofIssue }: {
  trade?: Trade;
  open: boolean;
  tab: RightTab; onTab: (tab: RightTab) => void;
  sheet: Sheet | null; workflow: WallWorkflow | null; locked: boolean;
  items: TakeoffItem[]; classes: Classification[];
  hidden: Set<string>; onShow: (ids: string[], show: boolean) => void;
  selectedId: string | null;
  onRescan: () => void; onFindRooms: () => void;
  onVerifyScale: () => void; onPresetScale: (label: string) => void; onCalibrate: () => void;
  onMaterials: (id: string) => void; onHeights: (id: string) => void; onDouble: (id: string) => void; onDelete: (id: string) => void;
  /** Takeoff section: the legend wall types, under the quantities. */
  legendTree?: React.ReactNode;
  /** Walls section: the floor plans with every traced wall, its materials and the floor total. */
  floorsTree?: React.ReactNode;
  roofDetail?: RoofPageDetail | null;
  onUpdateRoofClass?: (patch: {
    detected_page_type: RoofPageCategory;
    review_status: "verified" | "corrected";
    drawing_number?: string;
    extracted_title?: string;
    note?: string;
  }) => Promise<void>;
  onRetryRoofOcr?: () => Promise<void>;
  onUpdatePagePitch?: (pitch: string) => Promise<void>;
  onUpdateItemPitch?: (itemId: string, pitch: string) => Promise<void>;
  onApproveRoofItem?: (itemId: string) => Promise<void>;
  onUnlockRoofItem?: (itemId: string) => Promise<void>;
  onOpenRoofPage?: (targetPageId: string) => void;
  activeClassId?: string | null;
  onSelectClass?: (classId: string) => void;
  roofLevels?: RoofLevel[];
  roofAssemblies?: RoofAssembly[];
  roofCalcs?: RoofCalculationResult[];
  roofIssues?: RoofReviewIssue[];
  roofAiStatus?: RoofAiStatus | null;
  roofSuggestion?: RoofMarkingInterpret | null;
  onApplyRoofSuggestion?: (suggestion: RoofMarkingInterpret) => Promise<void>;
  onDismissRoofSuggestion?: () => void;
  onPatchRoofItem?: (itemId: string, patch: {
    level_id?: string | null;
    assembly_id?: string | null;
    scope?: "new" | "demo";
    edge_role?: string | null;
    parapet_height_ft?: number | null;
  }) => Promise<void>;
  onRejectRoofItem?: (itemId: string, reason: string) => Promise<void>;
  onRecalculateRoof?: () => Promise<void>;
  onResolveRoofIssue?: (issueId: string, status: "resolved" | "dismissed") => Promise<void>;
}) {
  const studioCfg = getTradeStudioConfig(trade);
  const [preset, setPreset] = useState<string>(trade === "roofing" ? "roof_all" : "walls");
  const [roofCat, setRoofCat] = useState<RoofPageCategory>("Other / Unknown");
  const [roofNum, setRoofNum] = useState("");
  const [roofTitle, setRoofTitle] = useState("");
  const [roofNote, setRoofNote] = useState("");
  const [savingRoof, setSavingRoof] = useState(false);

  const roofCls = roofDetail?.page.classification;
  useEffect(() => {
    if (!roofDetail) return;
    const cat = roofDetail.page.classification?.detected_page_type;
    setRoofCat(ROOF_PAGE_CATEGORIES.includes(cat as RoofPageCategory) ? (cat as RoofPageCategory) : "Other / Unknown");
    setRoofNum(roofDetail.page.classification?.drawing_number || roofDetail.page.drawing_number || "");
    setRoofTitle(roofDetail.page.classification?.extracted_title || roofDetail.page.extracted_title || "");
    setRoofNote("");
  }, [roofDetail]);

  const classById = useMemo(() => new Map(classes.map((c) => [c.id, c])), [classes]);

  const has = !!sheet?.pixels_per_foot;
  const verified = !!sheet?.scale_verified && has;
  const running = workflow?.status === "queued" || workflow?.status === "running" || workflow?.status === "rendering";
  const found = trade === "roofing"
    ? (roofDetail ? roofDetail.entities.length : 0)
    : (workflow ? workflow.marks_found ?? workflow.walls.length : 0);

  const analysis = trade === "roofing"
    ? (!roofDetail
      ? { icon: "refresh" as const, cls: "busy", title: "Loading Roofing intelligence", text: "Reading page classification, OCR & extracted entities…" }
      : {
          icon: (roofCls?.review_status === "verified" || roofCls?.review_status === "corrected" ? "check" : "alert") as "check" | "alert",
          cls: roofCls?.review_status === "verified" || roofCls?.review_status === "corrected" ? "ok" : "todo",
          title: roofCls ? `${roofCls.detected_page_type} (${Math.round(roofCls.classification_confidence * 100)}%)` : "Unclassified",
          text: `${found} extracted entities · ${roofDetail.outbound_references.length} cross-refs · OCR: ${roofDetail.page.ocr_status}`,
        })
    : !workflow ? { icon: "alert" as const, cls: "todo", title: "Not analysed yet", text: "The analysis starts when the PDF is processed." }
    : running ? { icon: "refresh" as const, cls: "busy", title: "Analysing the drawing", text: workflow.message || "Looking for the wall tags of this plan…" }
    : workflow.status === "failed" ? { icon: "alert" as const, cls: "bad", title: "The analysis failed", text: workflow.message || "Try Re-analyze." }
    : workflow.status === "waiting_scale" || !workflow.scale_verified ? { icon: "alert" as const, cls: "todo", title: "Waiting for the scale", text: "Verify the scale, then the wall tags are found." }
    : { icon: "check" as const, cls: "ok", title: "Drawing analysed", text: `${found} ${found === 1 ? "element" : "elements"} detected` };

  // Quantities of this plan, from what is drawn on it.
  const quantities = useMemo(() => {
    const rows: { key: string; label: string; color: string; value: string; ids: string[] }[] = [];
    const linear = items.filter((i) => i.kind === "linear");
    if (linear.length) {
      const ids = [...new Set(linear.map((i) => i.classification_id))];
      // A double-traced wall is two items (one per face) over the same physical run: its second face carries
      // evidence.twin_of pointing at the first, so it is skipped here to keep this footprint total from doubling.
      const footprint = linear.filter((i) => !(i.evidence as { twin_of?: string } | null)?.twin_of);
      rows.push({ key: "walls", label: trade === "roofing" ? "Ridges & Flashing" : "Walls", color: classById.get(ids[0])?.color || "#3b82f6", ids,
        value: formatQty("linear", footprint.reduce((s, i) => s + (i.quantity || 0), 0)).split("  ")[0] });
    }
    const counts = new Map<string, number>();
    for (const i of items) if (i.kind === "count") counts.set(i.classification_id, (counts.get(i.classification_id) || 0) + (i.quantity || 0));
    for (const [id, n] of counts) {
      const c = classById.get(id);
      rows.push({ key: id, label: c?.name || "Count", color: c?.color || "#888", ids: [id], value: formatQty("count", n).split("  ")[0] });
    }
    const areas = items.filter((i) => i.kind === "area");
    if (areas.length) {
      const ids = [...new Set(areas.map((i) => i.classification_id))];
      const areaSum = areas.reduce((s, i) => s + (i.quantity || 0), 0);
      const val = trade === "roofing"
        ? `${Math.round(areaSum).toLocaleString()} sq ft (${(areaSum / 100).toFixed(2)} SQ)`
        : formatQty("area", areaSum).split("  ")[0];
      rows.push({ key: "areas", label: trade === "roofing" ? "Roof Areas" : "Areas", color: classById.get(ids[0])?.color || "#a855f7", ids, value: val });
    }
    return rows;
  }, [items, classById, trade]);

  const runTakeoff = () => {
    if (trade === "roofing") { onRescan(); return; }
    if (preset !== "rooms") onRescan();
    if (preset !== "walls") onFindRooms();
  };
  const autoBlocked = trade === "roofing" ? locked : (locked || (preset !== "rooms" && !verified));

  const sel = items.find((i) => i.id === selectedId) || null;
  const selClass = sel ? classById.get(sel.classification_id) : undefined;
  const ev = (sel?.evidence || {}) as { kind?: string; height_ft?: number; height_label?: string; face?: string;
    roof_pitch?: string; slope_factor?: number; plan_quantity?: number;
    approval_status?: string; rule_version?: number; level_id?: string; assembly_id?: string;
    scope?: string; edge_role?: string; parapet_height_ft?: number;
    parts?: { share: number; height_ft: number; height_label?: string }[] };
  const selCalcs = useMemo(() => (sel && roofCalcs ? roofCalcs.filter((c) => c.takeoff_item_id === sel.id) : []), [sel, roofCalcs]);
  const openRoofIssues = useMemo(() => (roofIssues ? roofIssues.filter((iss) => iss.status === "open") : []), [roofIssues]);
  const heightLabel = ev.parts?.length
    ? ev.parts.map((part) => part.height_label || `${part.height_ft} ft`).join(" · ")
    : ev.height_label || (ev.height_ft ? `${ev.height_ft} ft` : "Not set");
  const isWall = trade !== "roofing" && sel?.kind === "linear" && ev.kind === "wall_run";

  return (
    <aside className={`rp side ${open ? "" : "shut"}`} aria-label="Takeoff panel" aria-hidden={!open}>
      <div className="rp-tabs" role="tablist">
        <button type="button" role="tab" aria-selected={tab === "takeoff"} className={tab === "takeoff" ? "on" : ""} onClick={() => onTab("takeoff")}>Takeoff</button>
        <button type="button" role="tab" aria-selected={tab === "walls"} className={tab === "walls" ? "on" : ""} onClick={() => onTab("walls")}>{studioCfg.rightSecondTabLabel}</button>
      </div>

      <div className="rp-body side-body">
        {tab === "takeoff" && (
          <>
            <section className="rp-card">
              <h3>Drawing Analysis</h3>
              <div className={`rp-status ${analysis.cls}`}>
                <i><Icon name={analysis.icon} size={14} /></i>
                <div><b>{analysis.title}</b><span>{analysis.text}</span></div>
                <button type="button" className="rp-ghost" disabled={locked || (trade !== "roofing" && !workflow?.scale_verified)} onClick={onRescan}
                  title={trade === "roofing" ? "Run Roofing AI (Jev) & entity extraction" : (workflow?.scale_verified ? "Search this plan for its wall tags again" : "Verify the scale first")}>
                  <Icon name="refresh" size={14} />Re-analyze
                </button>
              </div>
            </section>

            <section className="rp-card">
              <div className="rp-head">
                <h3>Scale</h3>
                <span className={`rp-badge ${verified ? "ok" : "todo"}`}>{verified ? "Verified" : has ? "Not verified" : "Not set"}</span>
              </div>
              <p className="rp-muted">{has ? sheet?.scale_text || "Custom scale" : "No scale was found on this plan."}</p>
              {has && !verified && (
                <button type="button" className="rp-primary rp-wide" disabled={locked} onClick={onVerifyScale}>Yes, this scale is correct</button>
              )}
              <div className="rp-two">
                <button type="button" className="rp-ghost" disabled={locked} onClick={onCalibrate} title="Click two ends of a known length (K)">
                  <Icon name="calibrate" size={14} />Calibrate (2 Points)
                </button>
                <label className="rp-select">
                  <select aria-label="Pick from scale" value="" disabled={locked} onChange={(e) => e.target.value && onPresetScale(e.target.value)}>
                    <option value="">Pick from Scale</option>
                    {SCALE_PRESETS.map((p) => <option key={p.label} value={p.label}>{p.label}</option>)}
                  </select>
                </label>
              </div>
              {trade === "roofing" && onUpdatePagePitch && (
                <label className="rp-preset" style={{ marginTop: 8 }}>
                  <span>Sheet pitch:</span>
                  <select aria-label="Sheet default pitch" value={sheet?.wall_height_note || "0:12"} disabled={locked}
                    onChange={(e) => void onUpdatePagePitch(e.target.value)}>
                    {ROOF_PITCH_PRESETS.map((p) => <option key={p} value={p}>{p}</option>)}
                  </select>
                </label>
              )}
            </section>

            <section className="rp-card">
              <div className="rp-head">
                <h3><Icon name="sparkle" size={14} /> Auto Measure <span className="rp-ai">AI</span></h3>
              </div>
              <label className="rp-preset">
                <span>Preset:</span>
                <select value={preset} onChange={(e) => setPreset(e.target.value)} aria-label="What to measure">
                  {studioCfg.autoPresets.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
                </select>
              </label>
              <button type="button" className="rp-primary rp-wide" disabled={autoBlocked} onClick={runTakeoff}
                title={autoBlocked && !locked ? "Verify the scale first" : studioCfg.autoPresets.find((p) => p.id === preset)?.hint}>
                <Icon name="next" size={14} />{trade === "roofing" ? "Run Roofing AI (Jev)" : "Run Takeoff"}
              </button>
              {trade === "roofing" && roofAiStatus?.provider && roofAiStatus.provider.status && roofAiStatus.provider.status !== "ready" && roofAiStatus.provider.status !== "ok" && (
                <p className="rp-muted" style={{ marginTop: 6, fontSize: 11, color: "#eab308" }} role="status">
                  AI Provider ({roofAiStatus.provider.status}): {roofAiStatus.provider.error_message || "Deterministic fallback active"}
                </p>
              )}
              {trade === "roofing" && roofSuggestion && (
                <div style={{ marginTop: 8, padding: 8, borderRadius: 6, border: "1px solid #ca8a04", background: "rgba(234, 179, 8, 0.08)", fontSize: 12 }}>
                  <div className="rp-head" style={{ marginBottom: 4 }}>
                    <b>Suggested Marking: {roofSuggestion.component}</b>
                    <span className="rp-badge todo">{Math.round(roofSuggestion.confidence * 100)}%</span>
                  </div>
                  <p className="rp-muted" style={{ margin: "2px 0 6px" }}>{roofSuggestion.reason}</p>
                  {roofSuggestion.suggested_pitch && <div style={{ fontSize: 11 }}>Pitch: <b>{roofSuggestion.suggested_pitch}</b></div>}
                  {roofSuggestion.suggested_parapet_height_ft != null && <div style={{ fontSize: 11 }}>Cross-sheet parapet: <b>{roofSuggestion.suggested_parapet_height_ft} ft</b></div>}
                  {roofSuggestion.ai_error && (
                    <div style={{ fontSize: 11, color: "#f59e0b", marginTop: 3 }}>
                      AI ({roofSuggestion.ai_status}): {roofSuggestion.ai_error}
                    </div>
                  )}
                  {roofSuggestion.nearby_evidence.length > 0 && (
                    <div className="rp-muted" style={{ fontSize: 11, marginTop: 3 }}>
                      Nearby text: {roofSuggestion.nearby_evidence.slice(0, 2).map((e) => e.text).join(" · ")}
                    </div>
                  )}
                  <div className="rp-actions" style={{ marginTop: 6 }}>
                    {onApplyRoofSuggestion && (
                      <button type="button" className="rp-primary" onClick={() => void onApplyRoofSuggestion(roofSuggestion)}>Apply Suggestion</button>
                    )}
                    {onDismissRoofSuggestion && (
                      <button type="button" className="rp-ghost" onClick={onDismissRoofSuggestion}>Dismiss</button>
                    )}
                  </div>
                </div>
              )}
              {trade === "roofing" && classes.length > 0 && onSelectClass && (
                <label className="rp-preset" style={{ marginTop: 8 }}>
                  <span>Condition:</span>
                  <select aria-label="Active roofing condition" value={activeClassId || ""}
                    onChange={(e) => { if (e.target.value) onSelectClass(e.target.value); }}>
                    <option value="">Auto by tool</option>
                    {classes.map((c) => (
                      <option key={c.id} value={c.id}>
                        {(c.tag ? `${c.tag} · ` : "")}{c.name} ({c.kind})
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </section>

            <section className="rp-card">
              <h3>Detected Quantities</h3>
              {quantities.length ? (
                <ul className="rp-qty">
                  {quantities.map((r) => {
                    const shown = r.ids.some((id) => !hidden.has(id));
                    return (
                      <li key={r.key} className={shown ? "" : "off"}>
                        <i style={{ background: r.color }} aria-hidden="true" />
                        <span>{r.label}</span>
                        <b>{r.value}</b>
                        <button type="button" onClick={() => onShow(r.ids, !shown)} aria-pressed={shown} title={shown ? "Hide on the plan" : "Show on the plan"}
                          aria-label={`${shown ? "Hide" : "Show"} ${r.label}`}><Icon name={shown ? "eye" : "eyeoff"} size={14} /></button>
                      </li>
                    );
                  })}
                </ul>
              ) : <p className="rp-muted">{studioCfg.emptyTakeoffHint}</p>}
            </section>

            {legendTree}
          </>
        )}

        {tab === "walls" && (
          <>
            {trade === "roofing" && roofDetail && (
              <>
                <section className="rp-card">
                  <div className="rp-head">
                    <h3>Sheet Classification</h3>
                    <span className={`rp-badge ${roofCls?.review_status === "verified" || roofCls?.review_status === "corrected" ? "ok" : "todo"}`}>
                      {(roofCls?.review_status || "unverified").replace("_", " ")}
                    </span>
                  </div>
                  <div style={{ display: "grid", gap: 7, fontSize: 12 }}>
                    <label>Category
                      <select value={roofCat} onChange={(e) => setRoofCat(e.target.value as RoofPageCategory)} style={{ width: "100%" }}>
                        {ROOF_PAGE_CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
                      </select>
                    </label>
                    <label>Drawing # <input value={roofNum} onChange={(e) => setRoofNum(e.target.value)} style={{ width: "100%" }} /></label>
                    <label>Title <input value={roofTitle} onChange={(e) => setRoofTitle(e.target.value)} style={{ width: "100%" }} /></label>
                    <label>Audit Note <input value={roofNote} onChange={(e) => setRoofNote(e.target.value)} placeholder="Optional override reason" style={{ width: "100%" }} /></label>
                  </div>
                  <div className="rp-actions" style={{ marginTop: 8 }}>
                    {onUpdateRoofClass && (
                      <button type="button" className="rp-primary" disabled={savingRoof} onClick={async () => {
                        setSavingRoof(true);
                        try {
                          await onUpdateRoofClass({ detected_page_type: roofCat, review_status: "corrected", drawing_number: roofNum, extracted_title: roofTitle, note: roofNote });
                        } finally { setSavingRoof(false); }
                      }}>Save Correction</button>
                    )}
                    {onRetryRoofOcr && (
                      <button type="button" className="rp-ghost" onClick={() => void onRetryRoofOcr()}>Re-run OCR</button>
                    )}
                  </div>
                </section>

                <section className="rp-card">
                  <h3>Extracted Roofing Context ({roofDetail.entities.length})</h3>
                  {roofDetail.entities.length ? (
                    <ul className="rp-qty" style={{ maxHeight: 190, overflowY: "auto" }}>
                      {roofDetail.entities.slice(0, 30).map((ent) => (
                        <li key={ent.id}>
                          <span>{ent.category}: <b>{ent.label}</b></span>
                          <small className="rp-muted">{ent.source_type}</small>
                        </li>
                      ))}
                    </ul>
                  ) : <p className="rp-muted">No roofing context extracted yet.</p>}
                </section>

                <section className="rp-card">
                  <h3>Cross-Sheet References ({roofDetail.outbound_references.length + roofDetail.inbound_references.length})</h3>
                  {roofDetail.outbound_references.length ? (
                    <ul className="rp-qty">
                      {roofDetail.outbound_references.map((r) => (
                        <li key={r.id}>
                          <span>{r.reference_label} ({r.status})</span>
                          {r.target_page_id && onOpenRoofPage && (
                            <button type="button" className="rp-ghost" onClick={() => onOpenRoofPage(r.target_page_id!)}>Open →</button>
                          )}
                        </li>
                      ))}
                    </ul>
                  ) : <p className="rp-muted">No outbound cross-sheet callouts on this page.</p>}
                </section>
                <section className="rp-card">
                  <div className="rp-head">
                    <h3>Review Issues ({openRoofIssues.length})</h3>
                    {onRecalculateRoof && (
                      <button type="button" className="rp-ghost" onClick={() => void onRecalculateRoof()}>Recalculate</button>
                    )}
                  </div>
                  {openRoofIssues.length ? (
                    <ul className="rp-qty" style={{ maxHeight: 190, overflowY: "auto" }}>
                      {openRoofIssues.slice(0, 15).map((iss) => (
                        <li key={iss.id} style={{ alignItems: "flex-start", gap: 6 }}>
                          <div style={{ flex: 1 }}>
                            <div><b>[{iss.severity}]</b> {iss.title}</div>
                            <small className="rp-muted">{iss.required_action || iss.description}</small>
                          </div>
                          {onResolveRoofIssue && (
                            <button type="button" className="rp-ghost" onClick={() => void onResolveRoofIssue(iss.id, "resolved")}>Resolve</button>
                          )}
                        </li>
                      ))}
                    </ul>
                  ) : <p className="rp-muted">No open review issues for this sheet.</p>}
                </section>
              </>
            )}

            {floorsTree}

            {sel && (
            <section className="rp-card">
              <div className="rp-head">
                <h3><i className="rp-swatch" style={{ background: selClass?.color || "#888" }} />{selClass?.tag || selClass?.name || "Item"}</h3>
                <span className="rp-badge">{sel.kind === "linear" ? (isWall ? "Wall" : "Line") : sel.kind === "area" ? (trade === "roofing" ? "Roof Area" : "Area") : "Count"}</span>
              </div>
              {selClass?.name && selClass.name !== selClass.tag && <p className="rp-muted">{selClass.name}</p>}
              <dl className="rp-props">
                <dt>Quantity</dt><dd>{formatQty(sel.kind, sel.quantity).split("  ")[0]}</dd>
                {trade === "roofing" && (
                  <>
                    <dt>Approval</dt><dd>{String(ev.approval_status || "draft")}</dd>
                    {ev.rule_version ? <><dt>Rule Version</dt><dd>v{String(ev.rule_version)}</dd></> : null}
                    {onPatchRoofItem && (
                      <>
                        <dt>Scope</dt>
                        <dd>
                          <select aria-label="Roofing item scope" value={ev.scope || "new"} disabled={ev.approval_status === "approved"}
                            onChange={(e) => void onPatchRoofItem(sel.id, { scope: e.target.value as "new" | "demo" })}>
                            <option value="new">New work</option>
                            <option value="demo">Demolition / Tear-off</option>
                          </select>
                        </dd>
                        {sel.kind === "linear" && (
                          <>
                            <dt>Edge Role</dt>
                            <dd>
                              <select aria-label="Roofing edge role" value={ev.edge_role || ""} disabled={ev.approval_status === "approved"}
                                onChange={(e) => void onPatchRoofItem(sel.id, { edge_role: e.target.value || null })}>
                                {ROOF_EDGE_ROLES.map((r) => <option key={r || "none"} value={r}>{r || "Unassigned"}</option>)}
                              </select>
                            </dd>
                            {(ev.edge_role === "parapet" || ev.edge_role === "flashing" || ev.parapet_height_ft != null) && (
                              <>
                                <dt>Parapet Ht (ft)</dt>
                                <dd>
                                  <input aria-label="Parapet height in feet" type="number" step="0.25" min="0" max="50"
                                    style={{ width: 72 }}
                                    disabled={ev.approval_status === "approved"}
                                    defaultValue={ev.parapet_height_ft ?? ""}
                                    onBlur={(e) => {
                                      const v = parseFloat(e.target.value);
                                      if (Number.isFinite(v) && v !== ev.parapet_height_ft) {
                                        void onPatchRoofItem(sel.id, { parapet_height_ft: v });
                                      }
                                    }} />
                                </dd>
                              </>
                            )}
                          </>
                        )}
                        {roofLevels && roofLevels.length > 0 && (
                          <>
                            <dt>Roof Level</dt>
                            <dd>
                              <select aria-label="Roof level" value={ev.level_id || ""} disabled={ev.approval_status === "approved"}
                                onChange={(e) => void onPatchRoofItem(sel.id, { level_id: e.target.value || null })}>
                                <option value="">Unassigned</option>
                                {roofLevels.map((lv) => <option key={lv.id} value={lv.id}>{lv.code ? `${lv.code} · ` : ""}{lv.name}</option>)}
                              </select>
                            </dd>
                          </>
                        )}
                        {roofAssemblies && roofAssemblies.length > 0 && (
                          <>
                            <dt>Assembly</dt>
                            <dd>
                              <select aria-label="Roof assembly" value={ev.assembly_id || ""} disabled={ev.approval_status === "approved"}
                                onChange={(e) => void onPatchRoofItem(sel.id, { assembly_id: e.target.value || null })}>
                                <option value="">None linked</option>
                                {roofAssemblies.map((a) => <option key={a.id} value={a.id}>{a.code} · {a.name}{a.verified ? "" : " (pending)"}</option>)}
                              </select>
                            </dd>
                          </>
                        )}
                      </>
                    )}
                  </>
                )}
                {trade === "roofing" && sel.kind === "area" && (
                  <>
                    <dt>Roofing Squares</dt><dd>{sel.quantity ? `${(sel.quantity / 100).toFixed(2)} SQ` : "—"}</dd>
                    <dt>Slope Factor</dt><dd>{ev.slope_factor ? `${ev.slope_factor}x` : "1.0x"}</dd>
                    {onUpdateItemPitch && (
                      <>
                        <dt>Pitch</dt>
                        <dd>
                          <select aria-label="Item roof pitch" value={ev.roof_pitch || "0:12"}
                            disabled={(ev as Record<string, unknown>).approval_status === "approved"}
                            onChange={(e) => void onUpdateItemPitch(sel.id, e.target.value)}>
                            {ROOF_PITCH_PRESETS.map((p) => <option key={p} value={p}>{p}</option>)}
                          </select>
                        </dd>
                      </>
                    )}
                  </>
                )}
                {trade !== "roofing" && sel.kind === "linear" && <><dt>Height</dt><dd>{heightLabel}</dd></>}
                {isWall && <><dt>Trace</dt><dd>{ev.face ? "Double (one per face)" : "Single"}</dd></>}
                <dt>Points</dt><dd>{sel.points.length}</dd>
                {sel.holes?.length ? <><dt>Cutouts</dt><dd>{sel.holes.length}</dd></> : null}
                <dt>Drawn</dt><dd>{new Date(sel.created_at).toLocaleString()}</dd>
              </dl>
              {trade === "roofing" && selCalcs.length > 0 && (
                <div style={{ marginTop: 8, paddingTop: 8, borderTop: "1px solid var(--border, #2a2f3a)", fontSize: 12 }}>
                  <b>Layer Calculations ({selCalcs.length})</b>
                  <ul className="rp-qty" style={{ marginTop: 4 }}>
                    {selCalcs.map((c) => (
                      <li key={c.id} style={{ alignItems: "flex-start" }}>
                        <div style={{ flex: 1 }}>
                          <div><b>{c.material_name}</b> · {c.total_quantity != null ? `${c.total_quantity.toFixed(1)} ${c.unit}` : "Pending"}</div>
                          <small className="rp-muted">
                            {c.order_quantity != null ? `Order: ${c.order_quantity} ${c.packaging_unit} · ` : ""}
                            {c.waste_pct ? `Waste ${c.waste_pct}% · ` : ""}
                            {c.source_refs?.pending_reasons?.length ? `Pending: ${c.source_refs.pending_reasons.join(", ")}` : c.formula}
                          </small>
                        </div>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <div className="rp-actions">
                {trade === "roofing" && onApproveRoofItem && ev.approval_status !== "approved" && (
                  <button type="button" className="rp-primary" onClick={() => void onApproveRoofItem(sel.id)}>Approve</button>
                )}
                {trade === "roofing" && onRejectRoofItem && ev.approval_status !== "approved" && (
                  <button type="button" className="rp-ghost" onClick={() => void onRejectRoofItem(sel.id, "Estimator rejected item")}>Reject</button>
                )}
                {trade === "roofing" && onUnlockRoofItem && ev.approval_status === "approved" && (
                  <button type="button" className="rp-ghost" onClick={() => void onUnlockRoofItem(sel.id)}>Unlock</button>
                )}
                {isWall && <button type="button" className="rp-ghost" onClick={() => onMaterials(sel.id)}><Icon name="layers" size={14} />Materials</button>}
                {isWall && <button type="button" className="rp-ghost" onClick={() => onHeights(sel.id)}><Icon name="resize" size={14} />Split heights</button>}
                {isWall && !ev.face && <button type="button" className="rp-ghost" onClick={() => onDouble(sel.id)}><Icon name="double" size={14} />Double trace</button>}
                <button type="button" className="rp-ghost rp-danger" disabled={trade === "roofing" && (ev as Record<string, unknown>).approval_status === "approved"} onClick={() => onDelete(sel.id)}><Icon name="trash" size={14} />Delete</button>
              </div>
            </section>
            )}
            {!sel && <p className="rp-muted rp-pad">{studioCfg.selectItemHint}</p>}
          </>
        )}
      </div>
    </aside>
  );
}
