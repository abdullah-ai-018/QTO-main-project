"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ConditionsTable from "@/components/project/ConditionsTable";
import DashIcon from "@/components/dashboard/Icons";
import Icon from "@/components/layout/Icon";
import SummaryTable from "@/components/project/SummaryTable";
import AppShell from "@/components/layout/AppShell";
import ProcessingPopup, { GatedLink, ProcessingGateLine } from "@/components/project/ProcessingPopup";
import TrainingData from "@/components/project/TrainingData";
import WallDocuments, { type WallDocumentStatus } from "@/components/project/WallDocuments";
import { api, API_URL, downloadFile } from "@/lib/api";
import { dueText, sheetTypeLabel, STATUS } from "@/lib/format";
import type {
  PlanFile,
  Project,
  RoofBoqOut,
  RoofCondition,
  RoofDocument,
  RoofDocumentPage,
  RoofSheetSummary,
  Sheet,
} from "@/lib/types";

type Tab = "sheets" | "conditions" | "summary";
type SheetFilter = "all" | "plans" | "ceilings" | "other";

/** A page's picture, fetched when it is about to be seen: a long set opens at once instead of loading every page first. */
function Thumb({ sheet }: { sheet: Sheet }) {
  return <img className="thumb" src={`${API_URL}/sheets/${sheet.id}/thumbnail`} loading="lazy" decoding="async"
    alt={`${sheet.number} thumbnail`} />;
}

function scaleBadge(s: Sheet) {
  if (s.scale_verified && s.pixels_per_foot) {
    return <span className="badge ok" title="Verified scale">{s.scale_text || "Verified scale"}</span>;
  }
  return <span className="badge warn" title={s.scale_text || "Set a scale before annotating"}>Verify scale</span>;
}

const kindOf = (sheetType: string | null): SheetFilter =>
  sheetType === "floor_plan" ? "plans" : sheetType === "reflected_ceiling_plan" ? "ceilings" : "other";

export default function ProjectPage() {
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [loadError, setLoadError] = useState("");

  useEffect(() => {
    setLoadError("");
    api<Project>(`/projects/${id}`).then(setProject).catch((e) => setLoadError((e as Error).message));
  }, [id]);

  if (loadError) {
    return (
      <AppShell>
        <main className="page pj-page pj-proj">
          <div className="crumbs"><Link href="/projects">← Projects</Link></div>
          <div className="error" role="alert">{loadError}</div>
        </main>
      </AppShell>
    );
  }
  if (!project) {
    return (
      <AppShell>
        <main className="page pj-page pj-proj">
          <div className="crumbs"><Link href="/projects">← Projects</Link></div>
          <p className="muted">Loading project…</p>
        </main>
      </AppShell>
    );
  }
  if (project.trade === "roofing") {
    return <UnifiedRoofingProjectView id={id} project={project} onProjectChange={setProject} />;
  }
  return <DrywallProjectPage id={id} initialProject={project} onProjectChange={setProject} />;
}

type RoofFilter = "all" | "roof_plans" | "sections" | "details" | "schedules" | "specifications" | "demolition_plans" | "unclassified";

function matchesRoofFilter(page: RoofDocumentPage, f: RoofFilter): boolean {
  const cat = page.classification?.detected_page_type || "Other / Unknown";
  const rev = page.classification?.review_status || "unverified";
  if (f === "all") return true;
  if (f === "roof_plans") return cat === "Roof Plan" || cat === "Roof Framing Plan" || cat === "Roof Drainage Plan";
  if (f === "sections") return cat === "Building Section" || cat === "Building Elevation";
  if (f === "details") return cat === "Roof Detail";
  if (f === "schedules") return cat === "Roof Assembly Schedule";
  if (f === "specifications") return cat === "Roofing Specification";
  if (f === "demolition_plans") return cat === "Roof Demolition Plan";
  return cat === "Other / Unknown" || rev === "needs_review" || rev === "unverified";
}

function UnifiedRoofingProjectView({
  id,
  project,
  onProjectChange,
}: {
  id: string;
  project: Project;
  onProjectChange: (p: Project) => void;
}) {
  const [docs, setDocs] = useState<RoofDocument[]>([]);
  const [pages, setPages] = useState<RoofDocumentPage[]>([]);
  const [conditions, setConditions] = useState<RoofCondition[]>([]);
  const [summary, setSummary] = useState<RoofSheetSummary[]>([]);
  const [boq, setBoq] = useState<RoofBoqOut | null>(null);
  const [boqCat, setBoqCat] = useState<string>("all");
  const [tab, setTab] = useState<Tab>("sheets");
  const [filter, setFilter] = useState<RoofFilter>("all");
  const [q, setQ] = useState("");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");
  const [uploading, setUploading] = useState(false);
  const [over, setOver] = useState(false);
  const [uploadedHere, setUploadedHere] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const replaceInput = useRef<HTMLInputElement>(null);
  const replacing = useRef<RoofDocument | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("uploaded") === "1") setUploadedHere(true);
    const asked = params.get("tab");
    if (asked === "conditions" || asked === "summary") setTab(asked);
  }, []);

  const loadAll = useCallback(async () => {
    const [d, p, c, s, b] = await Promise.all([
      api<RoofDocument[]>(`/roofing/projects/${id}/documents`),
      api<RoofDocumentPage[]>(`/roofing/projects/${id}/pages`),
      api<RoofCondition[]>(`/roofing/projects/${id}/conditions`),
      api<RoofSheetSummary[]>(`/roofing/projects/${id}/summary/by-sheet`),
      api<RoofBoqOut>(`/roofing/projects/${id}/boq`).catch(() => null),
    ]);
    setDocs(d);
    setPages(p);
    setConditions(c);
    setSummary(s);
    if (b) setBoq(b);
  }, [id]);

  useEffect(() => { loadAll().catch((e) => setError((e as Error).message)); }, [loadAll]);

  const busy = docs.some((d) => !d.processing_done && d.status !== "failed");
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(() => loadAll().catch(() => {}), 2000);
    return () => clearInterval(t);
  }, [busy, loadAll]);

  async function upload(list: FileList | File[] | null, replacesId?: string) {
    const pdfs = Array.from(list || []).filter((f) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf"));
    if (!pdfs.length) {
      if (list && Array.from(list).length) setError("Only PDF files can be uploaded.");
      return;
    }
    setError("");
    setUploading(true);
    setUploadedHere(true);
    try {
      const notes: string[] = [];
      for (const file of pdfs) {
        const form = new FormData();
        form.append("file", file);
        const qs = replacesId ? `?replaces=${encodeURIComponent(replacesId)}` : "";
        const res = await api<RoofDocument>(`/roofing/projects/${id}/documents${qs}`, { form });
        if (res.restored === "restored") notes.push(`"${res.filename}" was restored from archive.`);
        else if (res.restored === "already_here") notes.push(`"${res.filename}" is already active in this project.`);
      }
      setInfo(notes.join(" "));
      await loadAll();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
      if (replaceInput.current) replaceInput.current.value = "";
      replacing.current = null;
    }
  }

  const shown = pages.filter((p) =>
    matchesRoofFilter(p, filter) &&
    (!q.trim() || `${p.drawing_number} ${p.extracted_title} ${p.classification?.detected_page_type || ""}`.toLowerCase().includes(q.trim().toLowerCase()))
  );
  const due = dueText(project.bid_due_date);

  return (
    <AppShell>
      <ProcessingPopup projectId={id} trade="roofing" uploading={uploading} modal={uploadedHere}>
        <main className={`page pj-page pj-proj ${over ? "over" : ""}`}
          onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setOver(true); } }}
          onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOver(false); }}
          onDrop={(e) => { e.preventDefault(); setOver(false); void upload(e.dataTransfer.files); }}>
          <div className="crumbs"><Link href="/projects">← Projects</Link></div>
          <div className="pj-title">
            <span className="pj-folder" aria-hidden="true"><DashIcon name="projects" size={22} /></span>
            <div>
              <h1>{project.name} <span className="cl-trade-badge">Roofing</span></h1>
              <div className="pj-meta">
                {project.client && <span>{project.client}</span>}
                {project.address && <span>{project.address}</span>}
                {project.bid_due_date && (
                  <span>Bid due {new Date(`${project.bid_due_date}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
                    {due && !["won", "lost", "submitted"].includes(project.status) && <span className={`due ${due.cls}`}> ({due.text.toLowerCase()})</span>}
                  </span>
                )}
              </div>
            </div>
            <div className="pj-acts">
              <button className="primary" disabled={uploading} onClick={() => fileInput.current?.click()}>
                <Icon name="upload" size={15} /> {uploading ? "Uploading…" : "Add PDF"}
              </button>
              <select value={project.status} onChange={(e) => void api<Project>(`/projects/${id}`, { method: "PATCH", body: { status: e.target.value } }).then(onProjectChange)} aria-label="Project status">
                {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
              </select>
              <button className="ghost danger" onClick={async () => {
                if (!confirm(`Delete project "${project.name}"? This cannot be undone.`)) return;
                await api(`/projects/${id}`, { method: "DELETE" });
                window.location.href = "/projects";
              }}><Icon name="trash" size={15} /> Delete</button>
            </div>
          </div>

          <input ref={fileInput} type="file" accept="application/pdf,.pdf" multiple hidden onChange={(e) => void upload(e.target.files)} />
          <input ref={replaceInput} type="file" accept="application/pdf,.pdf" hidden onChange={(e) => void upload(e.target.files, replacing.current?.id)} />

          <div className="tabs" role="tablist">
            {([["sheets", "Sheets"], ["conditions", "Roofing assemblies & conditions"], ["summary", "Quantities & export"]] as [Tab, string][]).map(([t, label]) => (
              <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>
                {label}{t === "sheets" && <span className="count">{pages.length}</span>}
              </button>
            ))}
          </div>
          {error && <div className="error" role="alert">{error}</div>}
          {info && <div className="notice-ok" role="status">{info}<button className="ghost small" onClick={() => setInfo("")} aria-label="Close">×</button></div>}

          {tab === "sheets" && (
            <>
              {docs.length > 0 && (
                <div className="stack" style={{ gap: 10, marginBottom: 18 }}>
                  {docs.map((d) => (
                    <section key={d.id} className="panel" aria-label={d.filename}>
                      <div className="panel-head" style={{ flexWrap: "wrap" }}>
                        <strong style={{ overflowWrap: "anywhere" }}>{d.filename}</strong>
                        <span className="spacer" />
                        <span className="small muted">{d.page_count} {d.page_count === 1 ? "page" : "pages"}</span>
                        <span className={`badge ${d.status === "failed" ? "warn" : d.processing_done ? "ok" : ""}`}>
                          {d.processing_done ? "Ready" : d.status}
                        </span>
                        {d.revision_label && <span className="badge">{d.revision_label}</span>}
                        <button type="button" className="ghost small" onClick={() => { replacing.current = d; replaceInput.current?.click(); }}>Replace PDF</button>
                        <button type="button" className="ghost small" onClick={() => void api(`/roofing/documents/${d.id}/retry`, { method: "POST" }).then(loadAll)}>Retry</button>
                        <button type="button" className="ghost small danger" onClick={async () => {
                          if (!confirm(`Archive "${d.filename}"?`)) return;
                          await api(`/roofing/documents/${d.id}`, { method: "DELETE" });
                          await loadAll();
                        }}>Remove</button>
                      </div>
                    </section>
                  ))}
                </div>
              )}

              {pages.length === 0 ? !docs.length && (
                <div className="empty">
                  <h3>No sheets yet</h3>
                  <p>Upload roof plans, framing, demo, sections, details, schedules, or specifications to open them in the Takeoff Studio.</p>
                  <div className="row" style={{ gap: 8, justifyContent: "center", flexWrap: "wrap" }}>
                    <button className="primary" disabled={uploading} onClick={() => fileInput.current?.click()}>Upload PDF</button>
                    <button type="button" className="ghost" disabled={uploading} onClick={() => void api<Project>(`/projects/${id}`, { method: "PATCH", body: { trade: "drywall" } }).then(onProjectChange).catch((e) => setError((e as Error).message))}>
                      Assign Drywall trade instead
                    </button>
                  </div>
                </div>
              ) : (
                <>
                  <div className="toolbar-row">
                    <div className="seg" role="group" aria-label="Roofing sheet category">
                      {([["all", "All"], ["roof_plans", "Roof Plans"], ["sections", "Sections"], ["details", "Details"], ["schedules", "Schedules"], ["specifications", "Specs"], ["demolition_plans", "Demo"], ["unclassified", "Needs Review"]] as [RoofFilter, string][]).map(([k, label]) => (
                        <button key={k} className={filter === k ? "active" : ""} onClick={() => setFilter(k)}>
                          {label} <span className="xs" style={{ opacity: .7 }}>{pages.filter((p) => matchesRoofFilter(p, k)).length}</span>
                        </button>
                      ))}
                    </div>
                    <div className="search">
                      <Icon name="search" size={15} />
                      <input placeholder="Sheet number or title" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search sheets" />
                    </div>
                  </div>
                  <ProcessingGateLine />
                  <div className="grid pj-sheets">
                    {shown.map((p, index) => (
                      <GatedLink key={p.id} href={`/projects/${id}/sheets/${p.id}`} className="sheet-card" delay={Math.min(index, 20) * 35}>
                        <img className="thumb" src={`${API_URL}/roofing/pages/${p.id}/thumbnail`} loading="lazy" decoding="async" alt={`${p.drawing_number || p.page_number} thumbnail`} />
                        <div className="meta">
                          <div className="num-title">
                            <strong>{p.drawing_number || `P-${p.page_number}`}</strong>
                            <span className="spacer" />
                            <span className={`badge ${p.scale_verified ? "ok" : "warn"}`}>{p.scale_verified ? (p.scale_text || "Verified scale") : "Verify scale"}</span>
                          </div>
                          <div className="small muted condensed" style={{ minHeight: 19, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {p.extracted_title || "Untitled"}
                          </div>
                          <div className="row" style={{ gap: 4 }}>
                            <span className="badge">{p.classification?.detected_page_type || "Other / Unknown"}</span>
                          </div>
                        </div>
                      </GatedLink>
                    ))}
                  </div>
                  {!shown.length && <div className="empty"><p style={{ margin: 0 }}>No sheets match.</p></div>}
                </>
              )}
            </>
          )}

          {tab === "conditions" && (
            <section className="panel">
              <div className="panel-head">
                <strong>Roofing Assemblies &amp; Conditions</strong>
                <span className="spacer" />
                <span className="small muted">{conditions.length} {conditions.length === 1 ? "condition" : "conditions"}</span>
              </div>
              <div className="table-wrap">
                <table className="list">
                  <thead><tr><th>Tag</th><th>Condition / Assembly</th><th>Kind</th><th>Default Pitch</th><th>Waste %</th><th>Notes</th></tr></thead>
                  <tbody>
                    {conditions.map((c) => (
                      <tr key={c.id}>
                        <td><span className="badge" style={{ borderColor: c.color }}>{c.tag || "—"}</span></td>
                        <td><strong>{c.name}</strong></td>
                        <td>{c.kind}</td>
                        <td>{c.pitch || "—"}</td>
                        <td>{c.waste_pct}%</td>
                        <td className="small muted">{c.assembly_spec || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {tab === "summary" && (
            <div className="stack" style={{ gap: 16 }}>
              <section className="panel">
                <div className="panel-head" style={{ flexWrap: "wrap", gap: 8 }}>
                  <strong>Roofing Bill of Quantities (BOQ) &amp; Export</strong>
                  {boq && (
                    <span className="small muted">
                      {boq.summary.total_boq_lines} lines · {boq.summary.approved_items} approved · {boq.summary.pending_boq_lines} pending · {boq.summary.unconfirmed_rules_count} [CONFIRM] rules open
                    </span>
                  )}
                  <span className="spacer" />
                  <button type="button" className="ghost small" onClick={() => void api(`/roofing/projects/${id}/recalculate`, { method: "POST" }).then(loadAll).then(() => setInfo("Recalculated BOQ and refreshed pending issues."))}>Recalculate</button>
                  <button type="button" className="primary" onClick={() => void downloadFile(`/roofing/projects/${id}/export.xlsx`, "roofing-takeoff.xlsx")}>Export 9-Sheet Excel</button>
                  <button type="button" className="ghost small" onClick={() => void downloadFile(`/roofing/projects/${id}/export.csv`, "roofing-takeoff.csv")}>Export CSV</button>
                </div>
                {boq && boq.lines.length > 0 ? (
                  <>
                    <div className="toolbar-row" style={{ marginBottom: 10 }}>
                      <div className="seg" role="group" aria-label="BOQ category">
                        {["all", "Pitched Roof", "Flat / Low-Slope Roof", "Insulation and Cover Board", "Flashing and Edge Metal", "Roof Accessories", "Demolition and Disposal"].map((c) => (
                          <button key={c} type="button" className={boqCat === c ? "active" : ""} onClick={() => setBoqCat(c)}>
                            {c === "all" ? `All (${boq.lines.length})` : `${c} (${boq.lines.filter((l) => l.category === c).length})`}
                          </button>
                        ))}
                      </div>
                    </div>
                    <div className="table-wrap">
                      <table className="list">
                        <thead>
                          <tr>
                            <th>Category</th><th>Sheet</th><th>Level</th><th>Plane / Assembly</th><th>Material</th><th>Scope</th><th>Pitch</th>
                            <th>Gross</th><th>Deduct</th><th>Net</th><th>Waste %</th><th>Waste</th><th>Total</th><th>Order</th><th>Unit</th><th>Product / Coverage</th><th>Rule</th><th>Status</th>
                          </tr>
                        </thead>
                        <tbody>
                          {boq.lines.filter((l) => boqCat === "all" || l.category === boqCat).map((l) => (
                            <tr key={l.calc_id}>
                              <td className="small">{l.category}</td>
                              <td><Link href={`/projects/${id}/sheets/${l.page_id}`}>{l.sheet_number}</Link></td>
                              <td className="small">{l.level_name}</td>
                              <td className="small">{l.roof_plane_label}{l.assembly_code ? ` · ${l.assembly_code}` : ""}</td>
                              <td><strong>{l.material_name}</strong></td>
                              <td className="small">{l.scope}</td>
                              <td>{l.pitch}</td>
                              <td>{l.gross_quantity ?? "PENDING"}</td>
                              <td>{l.deduction_quantity}</td>
                              <td>{l.net_quantity ?? "PENDING"}</td>
                              <td>{l.waste_pct}%</td>
                              <td>{l.is_pending ? "PENDING" : (l.waste_quantity ?? "—")}</td>
                              <td><strong>{l.is_pending ? "PENDING" : (l.total_quantity ?? "—")}</strong></td>
                              <td><strong>{l.order_quantity ?? (l.is_pending || l.product_name ? "PENDING" : "—")}</strong></td>
                              <td>{l.unit}</td>
                              <td className="small">{l.product_name || "—"}{l.coverage_per_unit ? ` (${l.coverage_per_unit} ${l.unit}/${l.packaging_unit})` : ""}</td>
                              <td className="small">v{l.rule_version}</td>
                              <td><span className={`badge ${l.approval_status === "approved" ? "ok" : l.is_pending ? "warn" : ""}`}>{l.approval_status}</span></td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                ) : (
                  <div className="table-wrap">
                    <table className="list">
                      <thead><tr><th>Sheet</th><th>Condition</th><th>Unit</th><th>Plan Qty</th><th>Pitch</th><th>Surface Qty</th><th>Waste %</th><th>Total w/ Waste</th><th>Squares</th></tr></thead>
                      <tbody>
                        {summary.flatMap((s) => s.rows.map((r) => (
                          <tr key={`${s.sheet_id}:${r.condition_id}`}>
                            <td><Link href={`/projects/${id}/sheets/${s.sheet_id}`}>{s.number}</Link></td>
                            <td>{r.name}</td>
                            <td>{r.unit}</td>
                            <td>{r.plan_quantity}</td>
                            <td>{r.pitch || "0:12"}</td>
                            <td>{r.surface_quantity}</td>
                            <td>{r.waste_pct}%</td>
                            <td>{r.total_with_waste}</td>
                            <td>{r.kind === "area" ? r.squares : "—"}</td>
                          </tr>
                        )))}
                        {summary.every((s) => !s.rows.length) && (
                          <tr><td colSpan={9} className="muted" style={{ textAlign: "center", padding: "24px 12px" }}>No roofing quantities measured yet. Open any sheet above to trace Roof Planes, Ridges, or Penetrations.</td></tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              {boq && (boq.pending_items.length > 0 || boq.open_issues.length > 0) && (
                <section className="panel">
                  <div className="panel-head">
                    <strong>Pending &amp; Unverified Warnings ({boq.pending_items.length + boq.open_issues.length})</strong>
                  </div>
                  <div className="table-wrap">
                    <table className="list">
                      <thead><tr><th>Type</th><th>Sheet</th><th>Item / Issue</th><th>Reason / Action</th></tr></thead>
                      <tbody>
                        {boq.pending_items.map((p) => (
                          <tr key={p.calc_id}>
                            <td><span className="badge warn">Pending Line</span></td>
                            <td>{p.sheet_number}</td>
                            <td>{p.material_name}</td>
                            <td className="small">{p.pending_reasons.join(", ") || "pending_review"}</td>
                          </tr>
                        ))}
                        {boq.open_issues.slice(0, 15).map((iss) => (
                          <tr key={iss.id}>
                            <td><span className="badge warn">{iss.issue_type}</span></td>
                            <td>{iss.sheet_number || "Project"}</td>
                            <td>{iss.title}</td>
                            <td className="small">{iss.required_action}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}
            </div>
          )}
        </main>
      </ProcessingPopup>
    </AppShell>
  );
}

function DrywallProjectPage({ id, initialProject, onProjectChange }: { id: string; initialProject: Project; onProjectChange: (p: Project) => void }) {
  const [project, setProject] = useState<Project | null>(initialProject);
  const [files, setFiles] = useState<PlanFile[]>([]);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [workflows, setWorkflows] = useState<WallDocumentStatus[]>([]);
  const [workflowError, setWorkflowError] = useState("");
  const [tab, setTab] = useState<Tab>("sheets");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");
  const [uploading, setUploading] = useState(false);
  const [over, setOver] = useState(false);
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<SheetFilter>("all");
  const fileInput = useRef<HTMLInputElement>(null);
  const replaceInput = useRef<HTMLInputElement>(null);
  const replacing = useRef<PlanFile | null>(null);
  const [wantUpload, setWantUpload] = useState(false);
  const [uploadedHere, setUploadedHere] = useState(false); // this person started the upload, so they wait behind the popup
  // The dashboard's new-project card uploads first and then opens the project here: the popup shows, as for an upload.
  useEffect(() => { if (new URLSearchParams(window.location.search).get("uploaded") === "1") setUploadedHere(true); }, []);
  // The plan viewer links straight to the wall types (?tab=conditions) and to the bill of quantities (?tab=summary).
  useEffect(() => {
    const asked = new URLSearchParams(window.location.search).get("tab");
    if (asked === "conditions" || asked === "summary") setTab(asked);
  }, []);

  const loadSheets = useCallback(async () => {
    const [f, s] = await Promise.all([
      api<PlanFile[]>(`/projects/${id}/files`),
      api<Sheet[]>(`/projects/${id}/sheets`),
    ]);
    setFiles(f);
    setSheets(s);
    return f;
  }, [id]);

  const loadWorkflow = useCallback(async () => {
    const result = await api<{ files: WallDocumentStatus[] }>(`/projects/${id}/wall-workflow`);
    setWorkflows(result.files);
    setWorkflowError("");
  }, [id]);

  useEffect(() => {
    loadSheets().catch((e) => setError(e.message));
  }, [loadSheets]);

  // Poll while any file is still being processed.
  const busy = files.some((f) => f.status === "uploaded" || f.status === "processing");
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(() => loadSheets().catch(() => {}), 2000);
    return () => clearInterval(t);
  }, [busy, loadSheets]);

  const fileStates = files.map((f) => `${f.id}:${f.status}`).join(",");
  useEffect(() => {
    if (!fileStates) return;
    loadWorkflow().catch((e: Error) => setWorkflowError(e.message));
  }, [fileStates, loadWorkflow]);

  const analyzing = workflows.some((workflow) => workflow.status === "queued" || workflow.status === "running");
  useEffect(() => {
    if (!analyzing) return;
    const timer = setInterval(() => loadWorkflow().catch((e: Error) => setWorkflowError(e.message)), 2500);
    return () => clearInterval(timer);
  }, [analyzing, loadWorkflow]);

  async function upload(list: FileList | File[] | null) {
    const pdfs = Array.from(list || []).filter((f) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf"));
    if (!pdfs.length) {
      if (list && Array.from(list).length) setError("Only PDF files can be uploaded.");
      return;
    }
    setError("");
    setUploading(true);
    setUploadedHere(true);
    try {
      const notes: string[] = [];
      for (const file of pdfs) {
        const form = new FormData();
        form.append("file", file);
        notes.push(restoredNote(await api<PlanFile>(`/projects/${id}/files`, { form })));
      }
      setInfo(notes.filter(Boolean).join(" "));
      await loadSheets();
    } catch (e) {
      setError((e as Error).message);
      await loadSheets().catch(() => {});
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  // Opened from the viewer's "Upload PDF": show the upload area.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("upload") === "1") setWantUpload(true);
  }, []);

  /** A PDF went wrong: upload the corrected one. The old one stays in use until the new one is ready, then it is
   * hidden (kept, not deleted). If the new one fails, the old one is simply kept. */
  async function replaceFile(list: FileList | null) {
    const old = replacing.current;
    const file = list?.[0];
    if (replaceInput.current) replaceInput.current.value = "";
    if (!old || !file) return;
    if (!confirm(`Replace "${old.filename}" with "${file.name}"? The old PDF stays in use until the new one is ready, then it is hidden. Nothing is deleted.`)) return;
    setError("");
    setUploading(true);
    setUploadedHere(true);
    try {
      const form = new FormData();
      form.append("file", file);
      setInfo(restoredNote(await api<PlanFile>(`/projects/${id}/files?replaces=${encodeURIComponent(old.id)}`, { form })));
      await loadSheets();
    } catch (e) {
      setError((e as Error).message);
      await loadSheets().catch(() => {});
    } finally {
      setUploading(false);
      replacing.current = null;
    }
  }

  async function removeFile(f: PlanFile) {
    if (!confirm(`Remove "${f.filename}" from this project? Its sheets and takeoff are kept: uploading the same PDF again brings everything back.`)) return;
    await api(`/files/${f.id}`, { method: "DELETE" });
    await loadSheets();
  }

  async function removeProject() {
    if (!project || !confirm(`Delete project "${project.name}" with all its plans and takeoff? This cannot be undone.`)) return;
    await api(`/projects/${id}`, { method: "DELETE" });
    window.location.href = "/projects";
  }

  async function setStatus(status: string) {
    setProject(await api<Project>(`/projects/${id}`, { method: "PATCH", body: { status } }));
  }

  const pageKinds = useMemo(() => new Map(workflows.flatMap((workflow) => workflow.pages)
    .filter((p) => p.kind).map((p) => [p.sheet_id, p.kind])), [workflows]);
  const counts = useMemo(() => {
    const c = { all: sheets.length, plans: 0, ceilings: 0, other: 0 };
    sheets.forEach((s) => { c[kindOf(pageKinds.get(s.id) || s.sheet_type)] += 1; });
    return c;
  }, [sheets, pageKinds]);
  const shown = sheets.filter((s) => (filter === "all" || kindOf(pageKinds.get(s.id) || s.sheet_type) === filter)
    && (!q.trim() || `${s.number} ${s.title}`.toLowerCase().includes(q.trim().toLowerCase())));
  const due = dueText(project?.bid_due_date || null);

  return (
    <AppShell>
      <ProcessingPopup projectId={id} uploading={uploading} modal={uploadedHere}>
      <main className={`page pj-page pj-proj ${over ? "over" : ""}`}
        onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setOver(true); } }}
        onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOver(false); }}
        onDrop={(e) => { e.preventDefault(); setOver(false); upload(e.dataTransfer.files); }}>
        <div className="crumbs"><Link href="/projects">← Projects</Link></div>
        {project && (
          <div className="pj-title">
            <span className="pj-folder" aria-hidden="true"><DashIcon name="projects" size={22} /></span>
            <div>
              <h1>{project.name}</h1>
              <div className="pj-meta">
                {project.client && <span>{project.client}</span>}
                {project.address && <span>{project.address}</span>}
                {project.bid_due_date && (
                  <span>Bid due {new Date(`${project.bid_due_date}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
                    {due && !["won", "lost", "submitted"].includes(project.status) && <span className={`due ${due.cls}`}> ({due.text.toLowerCase()})</span>}
                  </span>
                )}
                {!project.client && !project.address && !project.bid_due_date && <span>No client or bid date yet</span>}
              </div>
            </div>
            <div className="pj-acts">
              <button className={`primary ${wantUpload ? "wanted" : ""}`} disabled={uploading} title="Vector PDFs only. You can also drop a PDF anywhere on this page."
                onClick={() => fileInput.current?.click()}>
                <Icon name="upload" size={15} /> {uploading ? "Uploading…" : "Add PDF"}
              </button>
              <select value={project.status} onChange={(e) => setStatus(e.target.value)} aria-label="Project status">
                {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
              </select>
              <button className="ghost danger" onClick={removeProject}><Icon name="trash" size={15} /> Delete</button>
            </div>
          </div>
        )}
        <input ref={fileInput} type="file" accept="application/pdf,.pdf" multiple hidden onChange={(e) => upload(e.target.files)} />

        <div className="tabs" role="tablist">
          {([["sheets", "Sheets"], ["conditions", "Wall types & conditions"], ["summary", "Quantities & export"]] as [Tab, string][]).map(([t, label]) => (
            <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>
              {label}{t === "sheets" && <span className="count">{sheets.length}</span>}
            </button>
          ))}
        </div>
        {error && <div className="error" role="alert">{error}</div>}
        {info && <div className="notice-ok" role="status">{info}<button className="ghost small" onClick={() => setInfo("")} aria-label="Close">×</button></div>}

        {tab === "sheets" && (
          <>
            {workflowError && <p className="small error" role="alert">{workflowError}</p>}
            <WallDocuments projectId={id} files={files} workflows={workflows} onRefresh={loadWorkflow} onDelete={removeFile}
              onReplace={(f) => { replacing.current = f; replaceInput.current?.click(); }} />
            <input ref={replaceInput} type="file" accept="application/pdf,.pdf" hidden onChange={(e) => void replaceFile(e.target.files)} />

            {sheets.length === 0 ? (
              !files.length && (
                <div className="empty">
                  <h3>No sheets yet</h3>
                  <p>Upload the architectural set to start measuring.</p>
                  <div className="row" style={{ gap: 8, justifyContent: "center", flexWrap: "wrap" }}>
                    <button className="primary" disabled={uploading} onClick={() => fileInput.current?.click()}>Upload PDF</button>
                    <button type="button" className="ghost" disabled={uploading} onClick={() => void api<Project>(`/projects/${id}`, { method: "PATCH", body: { trade: "roofing" } }).then(onProjectChange).catch((e) => setError((e as Error).message))}>
                      Assign Roofing trade instead
                    </button>
                  </div>
                  <p className="xs pj-vector" style={{ marginTop: 8 }}>Vector PDFs only</p>
                </div>
              )
            ) : (
              <>
                <div className="toolbar-row">
                  <div className="seg" role="group" aria-label="Sheet type">
                    {([["all", "All"], ["plans", "Floor plans"], ["ceilings", "Ceiling plans"], ["other", "Other"]] as [SheetFilter, string][]).map(([k, label]) => (
                      <button key={k} className={filter === k ? "active" : ""} onClick={() => setFilter(k)}>
                        {label} <span className="xs" style={{ opacity: .7 }}>{counts[k]}</span>
                      </button>
                    ))}
                  </div>
                  <div className="search">
                    <Icon name="search" size={15} />
                    <input placeholder="Sheet number or title" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search sheets" />
                  </div>
                </div>
                <ProcessingGateLine />
                <div className="grid pj-sheets">
                  {shown.map((s, index) => {
                    const sheetType = pageKinds.get(s.id) || s.sheet_type;
                    return (
                      <GatedLink key={s.id} href={`/projects/${id}/sheets/${s.id}`} className="sheet-card"
                        delay={Math.min(index, 20) * 35}>
                        <Thumb sheet={s} />
                        <div className="meta">
                          <div className="num-title">
                            <strong>{s.number}</strong>
                            <span className="spacer" />
                            {sheetType === "floor_plan" && scaleBadge(s)}
                          </div>
                          <div className="small muted condensed" style={{ minHeight: 19, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {s.title || "Untitled"}
                          </div>
                          {(sheetType || s.walls_complete) && (
                            <div className="row" style={{ gap: 4 }}>
                              {sheetType && <span className="badge">{sheetTypeLabel(sheetType)}</span>}
                              {s.walls_complete && <span className="badge ok">Walls done</span>}
                            </div>
                          )}
                        </div>
                      </GatedLink>
                    );
                  })}
                </div>
                {!shown.length && <div className="empty"><p style={{ margin: 0 }}>No sheets match.</p></div>}
              </>
            )}
          </>
        )}

        {tab === "conditions" && <ConditionsTable projectId={id} />}
        {tab === "summary" && project && (
          <>
            <SummaryTable project={project} onProjectChange={setProject} />
            <TrainingData projectId={id} />
          </>
        )}
      </main>
      </ProcessingPopup>
    </AppShell>
  );
}

/** What to tell the estimator when an upload was a PDF the project already had. */
function restoredNote(file: PlanFile): string {
  if (file.restored === "restored") {
    return `"${file.filename}" was read here before, so its earlier work came back as it was`
      + `${file.restored_walls ? ` (${file.restored_walls} traced ${file.restored_walls === 1 ? "item" : "items"})` : ""}. Nothing was read again.`;
  }
  if (file.restored === "already_here") return `"${file.filename}" is already in this project, so it was not added twice.`;
  return "";
}
