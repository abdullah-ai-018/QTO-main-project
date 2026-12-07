"use client";

import { useEffect, useState } from "react";
import { api, useAuthedImage } from "@/lib/api";
import { usePopup } from "@/lib/popup";

interface Found {
  id: string;
  number: string;
  title: string;
  width: number;
  height: number;
}

interface Props {
  /** The floor plan the estimator is on (the sheet's project is looked up from it). */
  sheetId: string;
  /** The sheet name the estimator typed, e.g. A-501. */
  name: string;
  /** The point already chosen for this section, if any. */
  point: [number, number] | null;
  /** Gives back the point (in the section sheet's own pixels) and the sheet's printed number. */
  onPick: (point: [number, number], number: string) => void;
  onClose: () => void;
}

/**
 * Shows the named section sheet in full and takes one click: the place where the wall is cut. The point is stored in
 * the section sheet's own pixels, so the measurement is taken exactly there. Escape or the close button changes nothing.
 */
export default function SectionPointPicker({ sheetId, name, point, onPick, onClose }: Props) {
  const box = usePopup<HTMLDivElement>(onClose);
  const [found, setFound] = useState<Found | null>(null);
  const [error, setError] = useState("");
  const [chosen, setChosen] = useState<[number, number] | null>(point);
  const [natural, setNatural] = useState<{ w: number; h: number } | null>(null);

  useEffect(() => {
    let live = true;
    api<Found>(`/sheets/${sheetId}/named-section?name=${encodeURIComponent(name)}`)
      .then((r) => { if (live) setFound(r); })
      .catch((e) => { if (live) setError((e as Error).message); });
    return () => { live = false; };
  }, [sheetId, name]);

  const src = useAuthedImage(found ? `/sheets/${found.id}/image` : null, () => setError("The section sheet could not be loaded."));

  const onClick = (e: React.MouseEvent<HTMLImageElement>) => {
    const img = e.currentTarget;
    const r = img.getBoundingClientRect();
    const x = ((e.clientX - r.left) / r.width) * img.naturalWidth;
    const y = ((e.clientY - r.top) / r.height) * img.naturalHeight;
    setChosen([Math.round(x * 10) / 10, Math.round(y * 10) / 10]);
  };

  return (
    <div className="po-backdrop" role="dialog" aria-modal="true" aria-label={`Pick the wall cut on ${name}`} onClick={onClose}>
      <div ref={box} className="po" tabIndex={-1} onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: "92vw", maxHeight: "92vh", display: "flex", flexDirection: "column", gap: 8 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
          <strong>Click where the wall is cut on {found ? `${found.number}${found.title ? ` ${found.title}` : ""}` : name}</strong>
          <button type="button" className="ghost small" onClick={onClose}>Close</button>
        </div>
        {error && <p className="xs warn">{error}</p>}
        {!found && !error && <p className="xs muted">Finding the sheet…</p>}
        {found && src && (
          <div style={{ position: "relative", overflow: "auto", maxHeight: "70vh", border: "1px solid var(--line, #ccc)" }}>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={src} alt={`Sheet ${found.number}`} onClick={onClick} draggable={false}
              onLoad={(e) => setNatural({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })}
              style={{ display: "block", width: "100%", height: "auto", cursor: "crosshair" }} />
            {chosen && natural && (
              <span aria-hidden="true" style={{
                position: "absolute", left: `${(chosen[0] / natural.w) * 100}%`, top: `${(chosen[1] / natural.h) * 100}%`,
                width: 14, height: 14, marginLeft: -7, marginTop: -7, borderRadius: "50%", border: "2px solid #d62828",
                background: "rgba(214,40,40,0.25)", pointerEvents: "none",
              }} />
            )}
          </div>
        )}
        <div style={{ display: "flex", gap: 8, alignItems: "center", justifyContent: "flex-end" }}>
          <span className="xs muted">{chosen ? `Point ${chosen[0]}, ${chosen[1]} px` : "No point yet"}</span>
          <button type="button" disabled={!chosen || !found} onClick={() => chosen && found && onPick(chosen, found.number)}>
            Use this point
          </button>
        </div>
      </div>
    </div>
  );
}
