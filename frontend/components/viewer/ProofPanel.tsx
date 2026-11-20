"use client";

import { formatQty } from "@/lib/geometry";
import type { Classification, Point, TakeoffItem } from "@/lib/types";

const SOURCE: Record<string, string> = {
  ai: "Traced by Gemini and verified by Claude",
  vector: "Found in the PDF's vector lines",
  raster: "Found in the scanned image",
  manual: "Drawn by hand",
};

/** "Why is this wall here?" Everything saved when it was approved, plus every later change. */
export default function ProofPanel({ item, cls, onShowTag, onClearHoles }: {
  item: TakeoffItem;
  cls: Classification | undefined;
  onShowTag: (p: Point | null) => void;
  onClearHoles: () => void;
}) {
  const ev = item.evidence;
  return (
    <div className="card" style={{ padding: 10, margin: "12px 0" }}>
      <div className="row small">
        <span className="swatch" style={{ background: cls?.color }} />
        <strong style={{ flex: 1 }}>Proof: {cls?.name}</strong>
        <span className="muted">{formatQty(item.kind, item.quantity).split("  ")[0]}</span>
      </div>
      {!!item.holes?.length && (
        <div className="row small" style={{ marginTop: 6 }}>
          <span style={{ flex: 1 }}>{item.holes.length} cutout{item.holes.length > 1 ? "s" : ""} subtracted</span>
          <button className="ghost small" onClick={onClearHoles}>Remove cutouts</button>
        </div>
      )}
      {!ev ? (
        <p className="small muted">No proof saved for this item (made before proof tracking).</p>
      ) : (
        <div className="small" style={{ display: "grid", gap: 6, marginTop: 6 }}>
          <Row k="Found by">{SOURCE[ev.source] || ev.source}</Row>
          {ev.room_name && <Row k="Room">{ev.room_name}</Row>}
          {ev.geometry && (
            <Row k="Geometry">
              {ev.geometry.drawn_as || "lines"}
              {ev.geometry.thickness_in ? `, ${ev.geometry.thickness_in}" thick` : ""}
              {ev.geometry.length_ft ? `, ${ev.geometry.length_ft} ft as detected` : ""}
              {ev.geometry.area_sqft ? `, ${ev.geometry.area_sqft} sq ft as detected` : ""}
              {ev.geometry.width_in ? `, ${ev.geometry.width_in}" wide` : ""}
              {ev.geometry.moved ? " (shape changed by estimator)" : ""}
            </Row>
          )}
          {ev.tag && (
            <Row k="Tag on drawing">
              <strong>{ev.tag.text}</strong>{ev.tag.matched_type ? " = this wall type" : " (a different type was chosen)"}
              {ev.tag.at && <> · <button className="ghost small" onClick={() => onShowTag(ev.tag!.at)}>Show on sheet</button></>}
            </Row>
          )}
          {ev.wall_type && (
            <Row k="Wall type">
              {ev.wall_type.tag ? `${ev.wall_type.tag}: ` : ""}{ev.wall_type.name}
              {ev.wall_type.from === "ai" ? " (read from the legend by AI)" : ""}
              {ev.wall_type.notes && <div className="muted">{ev.wall_type.notes}</div>}
            </Row>
          )}
          {ev.wall_type?.drywall && (
            <Row k="Drywall scope">
              {ev.wall_type.drywall.is_drywall ? "Drywall" : ev.wall_type.drywall.is_drywall === false ? "Not drywall" : "Not decided"}
              {ev.wall_type.drywall.manual ? ` (set by hand by ${ev.wall_type.drywall.by})`
                : ev.wall_type.drywall.prob != null ? ` (${ev.wall_type.drywall.model || "Jev"}: ${Math.round(ev.wall_type.drywall.prob * 100)}% from the legend)` : ""}
              {ev.wall_type.drywall.legend_line && <div className="muted">&ldquo;{ev.wall_type.drywall.legend_line}&rdquo;</div>}
            </Row>
          )}
          {ev.ai?.trace?.map((t) => (
            <Row key={t.seed} k="Traced wall">
              Part of the tag <strong>{t.tag}</strong> wall: {t.segments.length} segment{t.segments.length === 1 ? "" : "s"}, {t.length_ft} ft in total
            </Row>
          ))}
          {ev.ai && (
            <Row k="AI check">
              <div style={{ color: ev.ai.verdict === "wall" ? "#16a34a" : "#b45309" }}>
                {ev.ai.why}{ev.ai.overridden ? " · estimator decided differently" : ""}
              </div>
              {ev.ai.votes.map((v, i) => (
                <div key={i} className="muted">
                  {v.model}: {v.is_wall ? (v.is_drywall ? "drywall wall" : "wall, not drywall") : "not a wall"}
                  {v.type_tag ? `, ${v.type_tag}` : ""} ({v.confidence}). &ldquo;{v.reason}&rdquo;
                </div>
              ))}
            </Row>
          )}
          {ev.note && <Row k="Note">{ev.note}</Row>}
          {ev.history && ev.history.length > 0 && (
            <Row k="History">
              {ev.history.map((h, i) => (
                <div key={i} className="muted">{new Date(h.at).toLocaleString()} · {h.by} · {h.action}</div>
              ))}
            </Row>
          )}
        </div>
      )}
    </div>
  );
}

function Row({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="muted" style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: 0.3 }}>{k}</div>
      <div>{children}</div>
    </div>
  );
}
