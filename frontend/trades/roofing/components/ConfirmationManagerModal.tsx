"use client";

import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import { roofingApi } from "../lib/roofingApi";
import type {
  RoofingAssembly,
  RoofingAuditEvent,
  RoofingLevel,
  RoofingProduct,
  RoofingReviewIssue,
  RoofingRuleProfile,
} from "../lib/types";

interface Props {
  projectId: string;
  ruleProfile: RoofingRuleProfile | null;
  levels: RoofingLevel[];
  products: RoofingProduct[];
  assemblies: RoofingAssembly[];
  openIssues: RoofingReviewIssue[];
  pitchOptions: string[];
  onClose: () => void;
  onRefresh: () => Promise<void>;
  onError: (msg: string) => void;
}

type ManagerTab = "rules" | "products" | "assemblies" | "levels" | "issues" | "audit";

export default function ConfirmationManagerModal({
  projectId,
  ruleProfile,
  levels,
  products,
  assemblies,
  openIssues,
  pitchOptions,
  onClose,
  onRefresh,
  onError,
}: Props) {
  const [tab, setTab] = useState<ManagerTab>("rules");
  const [busy, setBusy] = useState(false);
  const [auditEvents, setAuditEvents] = useState<RoofingAuditEvent[]>([]);

  // Rule draft edits
  const [ruleDrafts, setRuleDrafts] = useState<Record<string, { value: string; unit: string; note: string }>>({});

  // Product form
  const [editProductId, setEditProductId] = useState<string | null>(null);
  const [pName, setPName] = useState("");
  const [pCategory, setPCategory] = useState("membrane");
  const [pMfr, setPMfr] = useState("");
  const [pUnit, setPUnit] = useState("SF");
  const [pCoverage, setPCoverage] = useState("");
  const [pPkgUnit, setPPkgUnit] = useState("roll");
  const [pUnitsPerPkg, setPUnitsPerPkg] = useState("");
  const [pMinOrder, setPMinOrder] = useState("");
  const [pWaste, setPWaste] = useState("");
  const [pVerified, setPVerified] = useState(true);

  // Level form
  const [editLevelId, setEditLevelId] = useState<string | null>(null);
  const [lvName, setLvName] = useState("");
  const [lvCode, setLvCode] = useState("");
  const [lvSystem, setLvSystem] = useState<"flat" | "pitched" | "mixed">("flat");
  const [lvElevation, setLvElevation] = useState("");
  const [lvParapet, setLvParapet] = useState("");
  const [lvOverhang, setLvOverhang] = useState("");
  const [lvDownspout, setLvDownspout] = useState("");
  const [lvPitch, setLvPitch] = useState("");

  // Assembly form
  const [editAssemblyId, setEditAssemblyId] = useState<string | null>(null);
  const [aCode, setACode] = useState("");
  const [aName, setAName] = useState("");
  const [aSystem, setASystem] = useState<"flat" | "pitched">("flat");
  const [aScope, setAScope] = useState<"new" | "demo" | "existing_to_remain">("new");
  const [aWaste, setAWaste] = useState("");
  const [aLayers, setALayers] = useState<{ role: string; material_name: string; product_id: string; thickness: string; confirmed_waste_pct: string }[]>([
    { role: "membrane", material_name: "", product_id: "", thickness: "", confirmed_waste_pct: "" },
  ]);

  useEffect(() => {
    if (!ruleProfile) return;
    const init: Record<string, { value: string; unit: string; note: string }> = {};
    for (const [key, entry] of Object.entries(ruleProfile.rules)) {
      init[key] = {
        value: entry.value !== null && entry.value !== undefined ? String(entry.value) : "",
        unit: entry.unit || entry.allowed_units[0] || "",
        note: entry.note || "",
      };
    }
    setRuleDrafts(init);
  }, [ruleProfile]);

  useEffect(() => {
    if (tab !== "audit") return;
    roofingApi.audit(projectId).then((r) => setAuditEvents(r.events)).catch(() => undefined);
  }, [tab, projectId]);

  async function saveRuleAction(key: string, action: "confirm" | "reject" | "reopen") {
    const d = ruleDrafts[key];
    if (!d) return;
    setBusy(true);
    try {
      const parsedVal = d.value !== "" && !Number.isNaN(Number(d.value)) ? Number(d.value) : d.value;
      await roofingApi.updateRules(
        projectId,
        "project",
        {
          [key]:
            action === "confirm"
              ? { value: parsedVal, unit: d.unit || null, note: d.note, confirm: true }
              : action === "reopen"
                ? { status: "pending_confirmation", note: d.note }
                : { status: "rejected", note: d.note },
        },
        `Estimator ${action === "reopen" ? "reopened" : `${action}ed`} rule ${key}`,
      );
      await onRefresh();
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function resetProductForm() {
    setEditProductId(null);
    setPName("");
    setPCategory("membrane");
    setPMfr("");
    setPUnit("SF");
    setPCoverage("");
    setPPkgUnit("roll");
    setPUnitsPerPkg("");
    setPMinOrder("");
    setPWaste("");
    setPVerified(true);
  }

  function startEditProduct(prod: RoofingProduct) {
    setEditProductId(prod.id);
    setPName(prod.name);
    setPCategory(prod.category);
    setPMfr(prod.manufacturer || "");
    setPUnit(prod.unit || "SF");
    setPCoverage(prod.coverage_qty != null ? String(prod.coverage_qty) : "");
    setPPkgUnit(prod.packaging_unit || "unit");
    setPUnitsPerPkg(prod.units_per_package != null ? String(prod.units_per_package) : "");
    setPMinOrder(prod.min_order_qty != null ? String(prod.min_order_qty) : "");
    setPWaste(prod.confirmed_waste_pct != null ? String(prod.confirmed_waste_pct) : "");
    setPVerified(Boolean(prod.coverage_verified));
  }

  async function handleSaveProduct(e: React.FormEvent) {
    e.preventDefault();
    if (!pName.trim()) return;
    setBusy(true);
    try {
      const body = {
        name: pName.trim(),
        category: pCategory,
        manufacturer: pMfr.trim(),
        unit: pUnit,
        coverage_qty: pCoverage ? Number(pCoverage) : null,
        coverage_unit: pUnit,
        packaging_unit: pPkgUnit.trim() || "unit",
        units_per_package: pUnitsPerPkg !== "" ? Number(pUnitsPerPkg) : null,
        min_order_qty: pMinOrder !== "" ? Number(pMinOrder) : null,
        confirmed_waste_pct: pWaste !== "" ? Number(pWaste) : null,
        coverage_verified: pVerified,
      };
      if (editProductId) {
        await roofingApi.updateProduct(editProductId, body);
      } else {
        await roofingApi.createProduct({ project_id: projectId, ...body });
      }
      resetProductForm();
      await onRefresh();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteProduct(prod: RoofingProduct) {
    if (!confirm(`Delete Roofing product "${prod.name}"? Assigned calculations will unlink cleanly without touching shared sheets.`)) return;
    setBusy(true);
    try {
      await roofingApi.deleteProduct(prod.id);
      if (editProductId === prod.id) resetProductForm();
      await onRefresh();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleToggleProductVerified(prod: RoofingProduct) {
    setBusy(true);
    try {
      await roofingApi.updateProduct(prod.id, { coverage_verified: !prod.coverage_verified });
      await onRefresh();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function resetLevelForm() {
    setEditLevelId(null);
    setLvName("");
    setLvCode("");
    setLvSystem("flat");
    setLvElevation("");
    setLvParapet("");
    setLvOverhang("");
    setLvDownspout("");
    setLvPitch("");
  }

  function startEditLevel(lv: RoofingLevel) {
    setEditLevelId(lv.id);
    setLvName(lv.name);
    setLvCode(lv.code || "");
    setLvSystem((lv.roof_system as "flat" | "pitched" | "mixed") || "flat");
    setLvElevation(lv.elevation_ft != null ? String(lv.elevation_ft) : "");
    setLvParapet(lv.parapet_height_ft != null ? String(lv.parapet_height_ft) : "");
    setLvOverhang(lv.overhang_width_ft != null ? String(lv.overhang_width_ft) : "");
    setLvDownspout(lv.downspout_height_ft != null ? String(lv.downspout_height_ft) : "");
    setLvPitch(lv.default_pitch || "");
  }

  async function handleSaveLevel(e: React.FormEvent) {
    e.preventDefault();
    if (!lvName.trim()) return;
    setBusy(true);
    try {
      const body = {
        name: lvName.trim(),
        code: lvCode.trim(),
        roof_system: lvSystem,
        elevation_ft: lvElevation !== "" ? Number(lvElevation) : null,
        parapet_height_ft: lvParapet ? Number(lvParapet) : null,
        overhang_width_ft: lvOverhang ? Number(lvOverhang) : null,
        downspout_height_ft: lvDownspout ? Number(lvDownspout) : null,
        default_pitch: lvPitch || null,
      };
      if (editLevelId) {
        await roofingApi.updateLevel(editLevelId, body);
      } else {
        await roofingApi.createLevel(projectId, body);
      }
      resetLevelForm();
      await onRefresh();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteLevel(lv: RoofingLevel) {
    if (!confirm(`Delete Roof Level "${lv.name}"? Assigned roof planes will be unlinked cleanly.`)) return;
    setBusy(true);
    try {
      await roofingApi.deleteLevel(lv.id);
      if (editLevelId === lv.id) resetLevelForm();
      await onRefresh();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function resetAssemblyForm() {
    setEditAssemblyId(null);
    setACode("");
    setAName("");
    setASystem("flat");
    setAScope("new");
    setAWaste("");
    setALayers([{ role: "membrane", material_name: "", product_id: "", thickness: "", confirmed_waste_pct: "" }]);
  }

  function startEditAssembly(asm: RoofingAssembly) {
    setEditAssemblyId(asm.id);
    setACode(asm.code);
    setAName(asm.name);
    setASystem((asm.roof_system as "flat" | "pitched") || "flat");
    setAScope((asm.scope as "new" | "demo" | "existing_to_remain") || "new");
    setAWaste(asm.confirmed_waste_pct != null ? String(asm.confirmed_waste_pct) : "");
    setALayers(
      asm.layers.length
        ? asm.layers.map((l) => ({
            role: l.role || "membrane",
            material_name: l.material_name || "",
            product_id: l.product_id || "",
            thickness: l.thickness || "",
            confirmed_waste_pct: l.confirmed_waste_pct != null ? String(l.confirmed_waste_pct) : "",
          }))
        : [{ role: "membrane", material_name: "", product_id: "", thickness: "", confirmed_waste_pct: "" }],
    );
  }

  async function handleSaveAssembly(e: React.FormEvent) {
    e.preventDefault();
    if (!aCode.trim() || !aName.trim()) return;
    setBusy(true);
    try {
      const cleanLayers = aLayers
        .filter((l) => l.material_name.trim())
        .map((l, idx) => ({
          layer_order: idx,
          role: l.role,
          material_name: l.material_name.trim(),
          product_id: l.product_id || null,
          thickness: l.thickness.trim(),
          confirmed_waste_pct: l.confirmed_waste_pct !== "" ? Number(l.confirmed_waste_pct) : null,
        }));
      const body = {
        code: aCode.trim(),
        name: aName.trim(),
        roof_system: aSystem,
        scope: aScope,
        confirmed_waste_pct: aWaste !== "" ? Number(aWaste) : null,
        verified: true,
        layers: cleanLayers as never,
      };
      if (editAssemblyId) {
        await roofingApi.updateAssembly(editAssemblyId, body);
      } else {
        await roofingApi.createAssembly(projectId, body);
      }
      resetAssemblyForm();
      await onRefresh();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteAssembly(asm: RoofingAssembly) {
    if (!confirm(`Delete Roofing assembly "${asm.code} · ${asm.name}"? Assigned items will be recalculated cleanly.`)) return;
    setBusy(true);
    try {
      await roofingApi.deleteAssembly(asm.id);
      if (editAssemblyId === asm.id) resetAssemblyForm();
      await onRefresh();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleToggleAssemblyVerified(asm: RoofingAssembly) {
    setBusy(true);
    try {
      await roofingApi.updateAssembly(asm.id, { verified: !asm.verified });
      await onRefresh();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleResolveIssue(issueId: string, status: "resolved" | "dismissed") {
    setBusy(true);
    try {
      await roofingApi.resolveIssue(issueId, status, `Updated via Confirmation Manager (${status})`);
      await onRefresh();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rf-modal-backdrop" role="dialog" aria-modal="true" aria-label="Roofing Confirmations & Configuration" onClick={onClose}>
      <div className="rf-modal" onClick={(e) => e.stopPropagation()}>
        <div className="rf-modal-head">
          <div>
            <strong>Roofing Confirmation &amp; Estimating Configuration</strong>
            <div className="xs muted">
              Rule Profile v{ruleProfile?.version ?? 1} · {ruleProfile?.pending_confirmations ?? 0} pending rules · {openIssues.length} open issues
            </div>
          </div>
          <button type="button" className="ghost icon small" onClick={onClose} aria-label="Close">
            <Icon name="close" size={16} />
          </button>
        </div>

        <div className="rf-modal-tabs">
          <button type="button" className={tab === "rules" ? "on" : ""} onClick={() => setTab("rules")}>
            [CONFIRM] Rules ({ruleProfile?.pending_confirmations ?? 0} pending)
          </button>
          <button type="button" className={tab === "products" ? "on" : ""} onClick={() => setTab("products")}>
            Products &amp; Coverage ({products.length})
          </button>
          <button type="button" className={tab === "assemblies" ? "on" : ""} onClick={() => setTab("assemblies")}>
            Assemblies &amp; Layers ({assemblies.length})
          </button>
          <button type="button" className={tab === "levels" ? "on" : ""} onClick={() => setTab("levels")}>
            Roof Levels ({levels.length})
          </button>
          <button type="button" className={tab === "issues" ? "on" : ""} onClick={() => setTab("issues")}>
            Open Issues ({openIssues.length})
          </button>
          <button type="button" className={tab === "audit" ? "on" : ""} onClick={() => setTab("audit")}>
            Audit History
          </button>
        </div>

        <div className="rf-modal-body">
          {tab === "rules" && ruleProfile && (
            <div className="rf-table-wrap">
              <table className="rf-table">
                <thead>
                  <tr>
                    <th>Rule</th>
                    <th>Status</th>
                    <th>Value</th>
                    <th>Unit</th>
                    <th>Note</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(ruleProfile.rules).map(([key, entry]) => {
                    const draft = ruleDrafts[key] || { value: "", unit: "", note: "" };
                    return (
                      <tr key={key}>
                        <td>
                          <strong>{entry.label}</strong>
                          <div className="xs muted">{entry.description}</div>
                        </td>
                        <td><span className={`rf-badge ${entry.status}`}>{entry.status}</span></td>
                        <td>
                          <input
                            type="text"
                            value={draft.value}
                            onChange={(e) => setRuleDrafts((m) => ({ ...m, [key]: { ...draft, value: e.target.value } }))}
                            placeholder="Explicit value..."
                            style={{ width: 110 }}
                          />
                        </td>
                        <td>
                          <select
                            value={draft.unit}
                            onChange={(e) => setRuleDrafts((m) => ({ ...m, [key]: { ...draft, unit: e.target.value } }))}
                          >
                            {entry.allowed_units.map((u) => <option key={u} value={u}>{u}</option>)}
                          </select>
                        </td>
                        <td>
                          <input
                            type="text"
                            value={draft.note}
                            onChange={(e) => setRuleDrafts((m) => ({ ...m, [key]: { ...draft, note: e.target.value } }))}
                            placeholder="Estimator note"
                            style={{ width: 140 }}
                          />
                        </td>
                        <td>
                          <div className="rf-btn-row">
                            <button type="button" className="primary small" disabled={busy || !draft.value.trim()} onClick={() => void saveRuleAction(key, "confirm")}>
                              Confirm
                            </button>
                            <button type="button" className="small" disabled={busy} onClick={() => void saveRuleAction(key, "reject")}>
                              Reject
                            </button>
                            {entry.status !== "pending_confirmation" && (
                              <button type="button" className="small" disabled={busy} onClick={() => void saveRuleAction(key, "reopen")}>
                                Reopen
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {tab === "products" && (
            <>
              <form onSubmit={handleSaveProduct} className="rf-card">
                <div className="rf-card-head">
                  <span>{editProductId ? "Edit Roofing Product" : "Add Verified Roofing Product"}</span>
                  {editProductId && (
                    <button type="button" className="small" onClick={resetProductForm}>Cancel Edit</button>
                  )}
                </div>
                <div className="rf-grid2">
                  <div className="rf-field">
                    <label>Product Name</label>
                    <input value={pName} onChange={(e) => setPName(e.target.value)} placeholder="Carlisle 60 mil TPO" required />
                  </div>
                  <div className="rf-field">
                    <label>Manufacturer</label>
                    <input value={pMfr} onChange={(e) => setPMfr(e.target.value)} placeholder="Carlisle / GAF / Firestone" />
                  </div>
                  <div className="rf-field">
                    <label>Category</label>
                    <select value={pCategory} onChange={(e) => setPCategory(e.target.value)}>
                      <option value="membrane">Membrane</option>
                      <option value="shingle">Shingles</option>
                      <option value="underlayment">Underlayment</option>
                      <option value="ice_water_shield">Ice &amp; Water Shield</option>
                      <option value="insulation">Polyiso / Insulation</option>
                      <option value="cover_board">Cover Board</option>
                      <option value="flashing">Flashing / Edge Metal</option>
                      <option value="accessory">Accessory</option>
                    </select>
                  </div>
                  <div className="rf-field">
                    <label>Unit / Coverage per Pkg</label>
                    <div style={{ display: "flex", gap: 6 }}>
                      <input type="number" step="0.01" value={pCoverage} onChange={(e) => setPCoverage(e.target.value)} placeholder="e.g. 1000" />
                      <select value={pUnit} onChange={(e) => setPUnit(e.target.value)} style={{ width: 80 }}>
                        <option value="SF">SF</option>
                        <option value="LF">LF</option>
                        <option value="EA">EA</option>
                        <option value="SQ">SQ</option>
                      </select>
                      <input value={pPkgUnit} onChange={(e) => setPPkgUnit(e.target.value)} placeholder="roll / bundle" style={{ width: 95 }} />
                    </div>
                  </div>
                  <div className="rf-field">
                    <label>Confirmed Waste %</label>
                    <input type="number" step="0.1" value={pWaste} onChange={(e) => setPWaste(e.target.value)} placeholder="Leave blank if pending" />
                  </div>
                  <div className="rf-field">
                    <label>Units/Pkg &amp; Min Order Qty</label>
                    <div style={{ display: "flex", gap: 6 }}>
                      <input type="number" step="0.1" value={pUnitsPerPkg} onChange={(e) => setPUnitsPerPkg(e.target.value)} placeholder="Pkg step (e.g. 1)" />
                      <input type="number" step="0.1" value={pMinOrder} onChange={(e) => setPMinOrder(e.target.value)} placeholder="Min order" />
                    </div>
                  </div>
                  <div className="rf-field" style={{ justifyContent: "flex-end" }}>
                    <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <input type="checkbox" checked={pVerified} onChange={(e) => setPVerified(e.target.checked)} style={{ width: "auto" }} />
                      Coverage Verified by Estimator
                    </label>
                  </div>
                </div>
                <button type="submit" className="primary small" disabled={busy}>
                  {editProductId ? "Save Product" : "Create Product"}
                </button>
              </form>

              <div className="rf-table-wrap">
                <table className="rf-table">
                  <thead>
                    <tr>
                      <th>Product</th>
                      <th>Category</th>
                      <th>Coverage</th>
                      <th>Waste %</th>
                      <th>Verified</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {products.map((p) => (
                      <tr key={p.id}>
                        <td><strong>{p.name}</strong><div className="xs muted">{p.manufacturer}</div></td>
                        <td>{p.category}</td>
                        <td>{p.coverage_qty ? `${p.coverage_qty} ${p.unit} / ${p.packaging_unit}` : "Unset"}</td>
                        <td>{p.confirmed_waste_pct !== null ? `${p.confirmed_waste_pct}%` : "Pending"}</td>
                        <td><span className={`rf-badge ${p.coverage_verified ? "approved" : "pending"}`}>{p.coverage_verified ? "Verified" : "Unverified"}</span></td>
                        <td>
                          <div className="rf-btn-row">
                            <button type="button" className="small" disabled={busy} onClick={() => void handleToggleProductVerified(p)}>
                              {p.coverage_verified ? "Unverify" : "Verify Coverage"}
                            </button>
                            <button type="button" className="small" disabled={busy} onClick={() => startEditProduct(p)}>
                              Edit
                            </button>
                            <button type="button" className="small" disabled={busy} onClick={() => void handleDeleteProduct(p)}>
                              Delete
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {tab === "assemblies" && (
            <>
              <form onSubmit={handleSaveAssembly} className="rf-card">
                <div className="rf-card-head">
                  <span>{editAssemblyId ? "Edit Roofing Assembly" : "Create Verified Roofing Assembly"}</span>
                  {editAssemblyId && (
                    <button type="button" className="small" onClick={resetAssemblyForm}>Cancel Edit</button>
                  )}
                </div>
                <div className="rf-grid2">
                  <div className="rf-field">
                    <label>Assembly Code</label>
                    <input value={aCode} onChange={(e) => setACode(e.target.value)} placeholder="RA-1" required />
                  </div>
                  <div className="rf-field">
                    <label>Assembly Name</label>
                    <input value={aName} onChange={(e) => setAName(e.target.value)} placeholder="60 mil TPO over R-30 Polyiso" required />
                  </div>
                  <div className="rf-field">
                    <label>Roof System</label>
                    <select value={aSystem} onChange={(e) => setASystem(e.target.value as "flat" | "pitched")}>
                      <option value="flat">Flat / Low-Slope</option>
                      <option value="pitched">Pitched</option>
                    </select>
                  </div>
                  <div className="rf-field">
                    <label>Scope</label>
                    <select value={aScope} onChange={(e) => setAScope(e.target.value as "new" | "demo" | "existing_to_remain")}>
                      <option value="new">New</option>
                      <option value="demo">Demo</option>
                      <option value="existing_to_remain">Existing to Remain</option>
                    </select>
                  </div>
                  <div className="rf-field">
                    <label>Assembly Confirmed Waste %</label>
                    <input type="number" step="0.1" value={aWaste} onChange={(e) => setAWaste(e.target.value)} placeholder="Optional assembly waste %" />
                  </div>
                </div>
                <div className="rf-card-head">
                  <span>Material Layers</span>
                  <button
                    type="button"
                    className="small"
                    onClick={() => setALayers((ls) => [...ls, { role: "insulation", material_name: "", product_id: "", thickness: "", confirmed_waste_pct: "" }])}
                  >
                    + Add Layer
                  </button>
                </div>
                {aLayers.map((ly, idx) => (
                  <div key={idx} className="rf-grid2">
                    <select
                      value={ly.role}
                      onChange={(e) => setALayers((ls) => ls.map((x, i) => (i === idx ? { ...x, role: e.target.value } : x)))}
                    >
                      <option value="membrane">Membrane</option>
                      <option value="shingle">Shingles</option>
                      <option value="underlayment">Underlayment</option>
                      <option value="ice_water_shield">Ice &amp; Water Shield</option>
                      <option value="vapor_barrier">Vapor Barrier</option>
                      <option value="insulation">Polyiso / Insulation</option>
                      <option value="cover_board">Cover Board</option>
                      <option value="tapered_insulation">Tapered Insulation</option>
                      <option value="flashing">Flashing</option>
                    </select>
                    <input
                      value={ly.material_name}
                      onChange={(e) => setALayers((ls) => ls.map((x, i) => (i === idx ? { ...x, material_name: e.target.value } : x)))}
                      placeholder="Layer material name"
                    />
                    <select
                      value={ly.product_id}
                      onChange={(e) => setALayers((ls) => ls.map((x, i) => (i === idx ? { ...x, product_id: e.target.value } : x)))}
                    >
                      <option value="">(Optional product coverage)</option>
                      {products.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                    </select>
                    <input
                      type="number"
                      step="0.1"
                      value={ly.confirmed_waste_pct}
                      onChange={(e) => setALayers((ls) => ls.map((x, i) => (i === idx ? { ...x, confirmed_waste_pct: e.target.value } : x)))}
                      placeholder="Confirmed waste %"
                    />
                  </div>
                ))}
                <button type="submit" className="primary small" disabled={busy}>
                  {editAssemblyId ? "Save Assembly" : "Create Verified Assembly"}
                </button>
              </form>

              <div className="rf-table-wrap">
                <table className="rf-table">
                  <thead>
                    <tr>
                      <th>Code &amp; Name</th>
                      <th>System</th>
                      <th>Layers</th>
                      <th>Status</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {assemblies.map((a) => (
                      <tr key={a.id}>
                        <td><strong>{a.code} · {a.name}</strong></td>
                        <td>{a.roof_system} ({a.scope})</td>
                        <td>{a.layers.map((l) => `${l.role}: ${l.material_name}`).join(" | ") || "—"}</td>
                        <td><span className={`rf-badge ${a.verified ? "approved" : "pending"}`}>{a.verified ? "Verified" : "Unverified"}</span></td>
                        <td>
                          <div className="rf-btn-row">
                            <button type="button" className="small" disabled={busy} onClick={() => void handleToggleAssemblyVerified(a)}>
                              {a.verified ? "Mark Unverified" : "Verify Assembly"}
                            </button>
                            <button type="button" className="small" disabled={busy} onClick={() => startEditAssembly(a)}>
                              Edit
                            </button>
                            <button type="button" className="small" disabled={busy} onClick={() => void handleDeleteAssembly(a)}>
                              Delete
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {tab === "levels" && (
            <>
              <form onSubmit={handleSaveLevel} className="rf-card">
                <div className="rf-card-head">
                  <span>{editLevelId ? "Edit Roof Level" : "Add Roof Level"}</span>
                  {editLevelId && (
                    <button type="button" className="small" onClick={resetLevelForm}>Cancel Edit</button>
                  )}
                </div>
                <div className="rf-grid2">
                  <div className="rf-field">
                    <label>Level Name</label>
                    <input value={lvName} onChange={(e) => setLvName(e.target.value)} placeholder="Main Flat Roof" required />
                  </div>
                  <div className="rf-field">
                    <label>Code</label>
                    <input value={lvCode} onChange={(e) => setLvCode(e.target.value)} placeholder="L1" />
                  </div>
                  <div className="rf-field">
                    <label>System</label>
                    <select value={lvSystem} onChange={(e) => setLvSystem(e.target.value as "flat" | "pitched" | "mixed")}>
                      <option value="flat">Flat / Low-Slope</option>
                      <option value="pitched">Pitched</option>
                      <option value="mixed">Mixed</option>
                    </select>
                  </div>
                  <div className="rf-field">
                    <label>Default Pitch</label>
                    <select value={lvPitch} onChange={(e) => setLvPitch(e.target.value)}>
                      <option value="">(Unset — set per plane)</option>
                      {pitchOptions.map((p) => <option key={p} value={p}>{p}</option>)}
                    </select>
                  </div>
                  <div className="rf-field">
                    <label>Elevation (ft) / Parapet Height (ft)</label>
                    <div style={{ display: "flex", gap: 6 }}>
                      <input type="number" step="0.1" value={lvElevation} onChange={(e) => setLvElevation(e.target.value)} placeholder="Elev ft" />
                      <input type="number" step="0.1" value={lvParapet} onChange={(e) => setLvParapet(e.target.value)} placeholder="3.5" />
                    </div>
                  </div>
                  <div className="rf-field">
                    <label>Overhang Width (ft) / Downspout Height (ft)</label>
                    <div style={{ display: "flex", gap: 6 }}>
                      <input type="number" step="0.1" value={lvOverhang} onChange={(e) => setLvOverhang(e.target.value)} placeholder="Overhang ft" />
                      <input type="number" step="0.1" value={lvDownspout} onChange={(e) => setLvDownspout(e.target.value)} placeholder="Downspout ft" />
                    </div>
                  </div>
                </div>
                <button type="submit" className="primary small" disabled={busy}>
                  {editLevelId ? "Save Roof Level" : "Create Roof Level"}
                </button>
              </form>

              <div className="rf-table-wrap">
                <table className="rf-table">
                  <thead>
                    <tr>
                      <th>Level</th>
                      <th>System</th>
                      <th>Elev (ft)</th>
                      <th>Default Pitch</th>
                      <th>Parapet (ft)</th>
                      <th>Overhang (ft)</th>
                      <th>Downspout (ft)</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {levels.map((lv) => (
                      <tr key={lv.id}>
                        <td><strong>{lv.code ? `${lv.code} · ` : ""}{lv.name}</strong></td>
                        <td>{lv.roof_system}</td>
                        <td>{lv.elevation_ft ?? "—"}</td>
                        <td>{lv.default_pitch || "—"}</td>
                        <td>{lv.parapet_height_ft ?? "—"}</td>
                        <td>{lv.overhang_width_ft ?? "—"}</td>
                        <td>{lv.downspout_height_ft ?? "—"}</td>
                        <td>
                          <div className="rf-btn-row">
                            <button type="button" className="small" disabled={busy} onClick={() => startEditLevel(lv)}>
                              Edit
                            </button>
                            <button type="button" className="small" disabled={busy} onClick={() => void handleDeleteLevel(lv)}>
                              Delete
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {tab === "issues" && (
            <div className="rf-table-wrap">
              <table className="rf-table">
                <thead>
                  <tr>
                    <th>Type &amp; Severity</th>
                    <th>Title</th>
                    <th>Required Estimator Action</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {openIssues.length === 0 ? (
                    <tr><td colSpan={4} className="muted">No open review issues.</td></tr>
                  ) : openIssues.map((iss) => (
                    <tr key={iss.id}>
                      <td><span className={`rf-badge ${iss.severity}`}>{iss.issue_type}</span></td>
                      <td><strong>{iss.title}</strong><div className="xs muted">{iss.description}</div></td>
                      <td>{iss.required_action}</td>
                      <td>
                        <div className="rf-btn-row">
                          <button type="button" className="primary small" disabled={busy} onClick={() => void handleResolveIssue(iss.id, "resolved")}>Resolve</button>
                          <button type="button" className="small" disabled={busy} onClick={() => void handleResolveIssue(iss.id, "dismissed")}>Dismiss</button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {tab === "audit" && (
            <div className="rf-table-wrap">
              <table className="rf-table">
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Actor</th>
                    <th>Entity</th>
                    <th>Action</th>
                    <th>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {auditEvents.map((ev) => (
                    <tr key={ev.id}>
                      <td className="xs muted">{ev.created_at ? ev.created_at.slice(0, 19).replace("T", " ") : ""}</td>
                      <td>{ev.actor_email}</td>
                      <td>{ev.entity_type}</td>
                      <td><strong>{ev.action}</strong></td>
                      <td>{ev.reason || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
