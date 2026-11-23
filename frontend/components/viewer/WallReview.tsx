"use client";

import Link from "next/link";
import { useId, useState } from "react";
import type { Sheet, WallReviewAction, WallWorkflow, WallWorkflowStage, WorkflowWall } from "@/lib/types";

const STAGES: { key: WallWorkflowStage; label: string }[] = [
  { key: "pdf_upload", label: "PDF upload" },
  { key: "page_classification", label: "Page classification" },
  { key: "wall_information", label: "Wall information extraction" },
  { key: "wall_identification", label: "Wall identification" },
  { key: "scale_verification", label: "Scale verification" },
  { key: "red_detection", label: "Auto detection" },
  { key: "gemini_annotation", label: "Gemini wall annotation" },
  { key: "claude_verification", label: "Claude verification" },
  { key: "estimator_review", label: "Estimator review" },
  { key: "final_results", label: "Final wall results" },
];

const REVIEW_LABEL = { pending: "Pending", kept: "Kept", removed: "Removed" };
const ACTION_LABEL: Record<string, string> = {
  keep: "Kept wall", remove: "Removed wall", change_type: "Changed wall type",
  reverify_requested: "Requested reverification", reverified: "Claude reverified wall",
  tag_matched_on_rescan: "Matched a printed tag on rescan",
};

export function needsWallReview(wall: WorkflowWall): boolean {
  return wall.requires_review || !(wall.review_tag || wall.wall_type) || (!!wall.annotation && !wall.annotation.boundaries.length) ||
    (!!wall.verification && (wall.verification.status === "needs_review" || wall.verification.issues.length > 0));
}

const readable = (value: string) => value.replaceAll("_", " ").replace(/^./, (first) => first.toUpperCase());
const confidenceLabel = (value: number | null) => value == null ? "" : `${Math.round(value * 100)}% confidence`;
function evidenceText(value: string | Record<string, unknown> | null | undefined) {
  if (typeof value === "string") return value;
  if (typeof value?.text === "string") return value.text;
  if (typeof value?.candidate_tag === "string") return `Candidate tag ${value.candidate_tag}`;
  return "";
}

interface Props {
  workflow: WallWorkflow | null;
  sheet: Sheet;
  busy: boolean;
  selected: string | null;
  showDetections: boolean;
  showAnnotations: boolean;
  onDetections: (show: boolean) => void;
  onAnnotations: (show: boolean) => void;
  onStart: () => void;
  onRescan: () => void;
  onVerifyScale: () => void;
  onCalibrate: () => void;
  onSelect: (wall: WorkflowWall) => void;
  onReview: (id: string, action: WallReviewAction, tag?: string) => void;
}

export default function WallReview(props: Props) {
  const { workflow, sheet, busy, selected } = props;
  if (!workflow) return <p className="small muted" role="status">Loading wall workflow…</p>;

  const { stage, status, walls, wall_types: types } = workflow;
  const scale = workflow.scale_verification ?? sheet.scale_verification;
  const verified = workflow.scale_verified;
  const running = status === "queued" || status === "running";
  const current = STAGES.findIndex((step) => step.key === stage);
  const otherPage = !!workflow.page_kind && workflow.page_kind !== "floor_plan";
  const needsCatalog = current < 3;
  const canStart = !needsCatalog && !otherPage && (
    status === "idle" || status === "failed" || (status === "waiting_scale" && verified)
  );
  const canReview = status === "done" && verified && (stage === "estimator_review" || stage === "final_results");
  const selectedWall = walls.find((wall) => wall.id === selected);
  const kept = walls.filter((wall) => wall.review_status === "kept").length;
  const removed = walls.filter((wall) => wall.review_status === "removed").length;
  const flagged = walls.filter((wall) => wall.review_status === "pending" && needsWallReview(wall)).length;
  const readyForOverlays = workflow.red_ready && verified;
  const annotated = walls.some((wall) => wall.annotation?.boundaries.length);
  const limitedRegions = workflow.coverage?.limited_regions || [];
  const unassigned = walls.filter((wall) => wall.review_status !== "removed" && !wall.review_type && !wall.wall_type).length;
  const callouts = workflow.coverage?.callouts_found;

  return (
    <div className="wall-review">
      <header className="wall-review-head">
        <h3>Wall workflow</h3>
        <span className="small muted">PDF page {workflow.page_number}{workflow.page_kind && ` · ${readable(workflow.page_kind)}`}</span>
      </header>
      <div className="wall-review-stage" aria-live="polite">
        <strong>{workflow.rescanning && stage === "wall_identification" ? "Rescanning wall coverage" : STAGES[current]?.label || "Wall processing"}</strong>
        <span className="small muted">{status === "waiting_scale" ? "Waiting for scale" : readable(status)}</span>
        {running && workflow.progress && workflow.progress.total > 0 && (
          <>
            <progress aria-label={STAGES[current]?.label || "Wall processing"} value={workflow.progress.completed} max={workflow.progress.total} />
            <span className="xs muted">{workflow.progress.completed} of {workflow.progress.total} processed</span>
          </>
        )}
      </div>
      <details className="wall-review-progress">
        <summary>Processing stages</summary>
        <ol>
          {STAGES.map((step, index) => {
            const unavailable = otherPage && index > 2;
            const complete = !unavailable && (index === 0 || index < current || (status === "done" && index === current && index !== 8));
            const active = !unavailable && index === current && !complete;
            return (
              <li key={step.key} aria-current={active ? "step" : undefined}>
                {step.label}<span>{unavailable ? "N/A" : step.key === "scale_verification" && verified
                  ? (scale?.method === "automatic" ? "Auto-verified" : "Estimator verified")
                  : complete ? "Complete" : active ? readable(status) : "Pending"}</span>
              </li>
            );
          })}
        </ol>
      </details>
      {workflow.error && <p className="wall-review-callout wall-review-error" role="alert">{workflow.error}</p>}
      {verified && !otherPage && (
        <p className="small muted" title={scale?.reason}>
          {scale?.method === "automatic" ? "Scale auto-verified from this PDF page" : "Scale verified by estimator"}
          {(scale?.label || sheet.scale_text) && ` · ${scale?.label || sheet.scale_text}`}
        </p>
      )}
      {status === "waiting_scale" && !verified && (
        <div className="wall-review-callout" role="status">
          <strong>Verify this page’s scale</strong>
          <span>{scale?.reason || "Annotation is paused. Compare the scale with a printed dimension or calibrate using a known distance."}</span>
          {sheet.pixels_per_foot && <span>Current scale: {sheet.scale_text || `${sheet.pixels_per_foot.toFixed(2)} px/ft`}</span>}
          <div className="wall-review-actions">
            {sheet.pixels_per_foot && <button disabled={busy} className="primary small" onClick={props.onVerifyScale}>Verify current scale</button>}
            <button disabled={busy} className="small" onClick={props.onCalibrate}>Calibrate</button>
          </div>
        </div>
      )}
      {canStart && (
        <button className="primary" disabled={busy} onClick={props.onStart}>
          {busy ? "Working…" : status === "failed" ? "Retry this page" : status === "waiting_scale" ? "Resume wall annotation" : "Process walls"}
        </button>
      )}
      {needsCatalog && !running && (
        <p className="small muted">Analyze wall information for this PDF on the <Link href={`/projects/${sheet.project_id}`}>project page</Link>.</p>
      )}
      {otherPage && !needsCatalog && <p className="small muted">Open a floor plan to inspect wall detections and annotations.</p>}
      {readyForOverlays && limitedRegions.length > 0 && (
        <div className="wall-review-callout" role="status">
          <strong>Wall coverage is incomplete</strong>
          <span>Review {limitedRegions.length} {limitedRegions.length === 1 ? "region" : "regions"} on the plan before relying on these results.</span>
          {[...new Set(limitedRegions.map((region) => region.reason))].map((reason) => <span key={reason}>{reason}</span>)}
        </div>
      )}
      {readyForOverlays && callouts != null && (
        <p className="small muted">{callouts} printed tag matches · {unassigned} unassigned walls on this page</p>
      )}
      {readyForOverlays && workflow.coverage?.tag_warning && (
        <p className="small wall-review-warning">{workflow.coverage.tag_warning}</p>
      )}
      {canReview && (limitedRegions.length > 0 || unassigned > 0) && (
        <button className="small" disabled={busy} onClick={props.onRescan}>Rescan wall coverage</button>
      )}
      {readyForOverlays && walls.length > 0 && (
        <fieldset className="wall-review-layers">
          <legend>Drawing layers</legend>
          <label className="check"><input type="checkbox" checked={props.showDetections} onChange={(event) => props.onDetections(event.target.checked)} />
            <span className="wall-red-key" />Auto detections</label>
          <label className="check"><input type="checkbox" checked={props.showAnnotations} disabled={!annotated}
            onChange={(event) => props.onAnnotations(event.target.checked)} />Gemini boundaries</label>
        </fieldset>
      )}
      {types.length > 0 && (
        <details className="wall-review-progress">
          <summary>Project wall type legend <span className="muted">({types.length})</span></summary>
          <ul className="wall-review-legend">
            {types.map((type) => (
              <li key={`${type.tag}:${type.sheet_id}:${type.page_number}`}>
                <span className="swatch" style={{ backgroundColor: type.color }} />
                <span><strong>{type.tag}</strong>
                  <span className="xs muted">PDF page {type.page_number}{(type.requires_review || type.conflicting_sources) && " · Definition needs review"}</span>
                  {type.description && <span className="small">{type.description}</span>}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {readyForOverlays && (walls.length > 0 ? (
        <section aria-label="Wall instances">
          <div className="wall-review-head">
            <h3>{stage === "final_results" ? "Final wall results" : "Wall instances"}</h3>
            <span className="small muted">{walls.length - kept - removed} pending · {kept} kept · {removed} removed</span>
          </div>
          {flagged > 0 && <p className="small wall-review-warning">{flagged} {flagged === 1 ? "wall needs" : "walls need"} attention</p>}
          {selectedWall && (
            <WallProperties key={`${selectedWall.id}:${selectedWall.review_tag || ""}`} wall={selectedWall} page={workflow.page_number}
              workflow={workflow} projectId={sheet.project_id} busy={busy || !canReview} running={running} onReview={props.onReview} />
          )}
          <ul className="wall-review-list">
            {[...walls].sort((a, b) => Number(b.review_status === "pending" && !!needsWallReview(b)) - Number(a.review_status === "pending" && !!needsWallReview(a))).map((wall) => {
              const corrected = types.find((type) => type.tag === wall.review_tag);
              return (
                <li key={wall.id}>
                  <button className={`cls-btn ${selected === wall.id ? "active" : ""}`} aria-pressed={selected === wall.id} onClick={() => props.onSelect(wall)}>
                    <span className="swatch" style={{ backgroundColor: corrected?.color || wall.color || "#86949b" }} />
                    <span>{wall.review_tag || wall.wall_type?.tag || wall.tag || "Unassigned"}<small className="wall-id">{wall.id.slice(0, 8)}</small></span>
                    <span className="qty">
                      {wall.review_status === "pending" && needsWallReview(wall) ? "Review" : REVIEW_LABEL[wall.review_status]}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      ) : status === "done" && !otherPage && <p className="small muted">No walls were detected on this page. Check the plan before completing the takeoff.</p>)}
    </div>
  );
}

function WallProperties({ wall, page, workflow, projectId, busy, running, onReview }: {
  wall: WorkflowWall; page: number; workflow: WallWorkflow; projectId: string; busy: boolean; running: boolean; onReview: Props["onReview"];
}) {
  const assignedTag = wall.review_tag || wall.wall_type?.tag || wall.tag || "";
  const [newTag, setNewTag] = useState(assignedTag);
  const wallTypeSelect = useId();
  const type = wall.review_type || workflow.wall_types.find((entry) => entry.tag === assignedTag) || wall.wall_type;
  const verification = wall.verification;
  const detectionEvidence = evidenceText(wall.evidence);
  const typeEvidence = evidenceText(type?.evidence);

  return (
    <article className="wall-review-properties" aria-label="Selected wall properties">
      <header className="wall-review-head">
        <strong>{assignedTag || "Unassigned wall"}</strong>
        <span className="badge">{REVIEW_LABEL[wall.review_status]}</span>
      </header>
      <dl>
        <dt>Wall ID</dt><dd>{wall.id}</dd>
        <dt>Floor plan</dt><dd>PDF page {page}</dd>
        {wall.review_tag && wall.review_tag !== wall.tag && <><dt>Detected tag</dt><dd>{wall.tag || "Unassigned"}</dd></>}
        {wall.confidence != null && <><dt>Detection</dt><dd>{confidenceLabel(wall.confidence)}</dd></>}
        {detectionEvidence && <><dt>Detection evidence</dt><dd>{detectionEvidence}</dd></>}
        {type && <><dt>Type source</dt><dd><Link href={`/projects/${projectId}/sheets/${type.sheet_id}`}>PDF page {type.page_number}</Link>{type.description && ` · ${type.description}`}</dd></>}
        {type?.material && <><dt>Material</dt><dd>{type.material}</dd></>}
        {type?.thickness && <><dt>Thickness</dt><dd>{type.thickness}</dd></>}
        {type?.assembly && <><dt>Assembly</dt><dd>{type.assembly}</dd></>}
        {typeEvidence && typeEvidence !== type?.description && <><dt>Type evidence</dt><dd>{typeEvidence}</dd></>}
        <dt>Gemini</dt><dd>{wall.annotation?.boundaries.length || 0} boundaries{wall.annotation?.confidence != null && ` · ${confidenceLabel(wall.annotation.confidence)}`}</dd>
      </dl>
      {wall.annotation?.reason && <p className="small muted">{wall.annotation.reason}</p>}
      <div className={`wall-review-callout ${verification && needsWallReview(wall) ? "wall-review-warning" : ""}`}>
        <strong>Claude verification{verification && ` · ${readable(verification.status)}`}</strong>
        <span>{verification?.reason || (running ? "Verification is processing." : "Verification has not run for this wall yet.")}</span>
        {verification?.confidence != null && <span>{confidenceLabel(verification.confidence)}</span>}
        {!!verification?.issues.length && <ul>{verification.issues.map((issue, i) => <li key={i}>{issue}</li>)}</ul>}
      </div>
      <div className="wall-review-actions">
        <button className="primary small" disabled={busy || wall.review_status === "kept"} onClick={() => onReview(wall.id, "keep")}>Keep Wall</button>
        <button className="small" disabled={busy || wall.review_status === "removed"} onClick={() => onReview(wall.id, "remove")}>Remove Wall</button>
        <button className="small" disabled={busy} onClick={() => onReview(wall.id, "reverify")}>Request Reverification</button>
      </div>
      {workflow.wall_types.length > 0 && (
        <div className="field small wall-review-edit">
          <label htmlFor={wallTypeSelect}>Wall type</label>
          <select id={wallTypeSelect} value={newTag} disabled={busy} onChange={(event) => setNewTag(event.target.value)}>
            <option value="">Choose a wall type</option>
            {workflow.wall_types.map((entry) => <option value={entry.tag} key={entry.tag}>{entry.tag}{entry.description ? ` · ${entry.description}` : ""}</option>)}
          </select>
          <button className="small" disabled={busy || !newTag || newTag === assignedTag}
            onClick={() => onReview(wall.id, "change_type", newTag)}>Change Wall Type</button>
        </div>
      )}
      {wall.history.length > 0 && (
        <details className="wall-review-progress">
          <summary>Decision history</summary>
          <ul className="wall-review-history">
            {[...wall.history].reverse().map((event, i) => (
              <li key={`${event.at}:${i}`}>
                {ACTION_LABEL[event.action] || readable(event.action)}{event.tag && ` · ${event.tag}`}
                <span className="xs muted">{event.by} · {new Date(event.at).toLocaleString()}</span>
                {event.note && <span>{event.note}</span>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </article>
  );
}
