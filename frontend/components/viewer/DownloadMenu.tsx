"use client";

import { useEffect, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";

/** A small file icon: a folded page with its type written on it. */
function FileBadge({ label, color }: { label: string; color: string }) {
  return (
    <svg className="dl-file" width="30" height="34" viewBox="0 0 30 34" aria-hidden="true">
      <path d="M4 1h15l8 8v22a2 2 0 01-2 2H4a2 2 0 01-2-2V3a2 2 0 012-2z" fill="#fff" stroke="#c4d2df" strokeWidth="1.2" />
      <path d="M19 1v6a2 2 0 002 2h6" fill="#eef3f8" stroke="#c4d2df" strokeWidth="1.2" />
      <rect x="2" y="18" width="21" height="10" rx="2" fill={color} />
      <text x="12.5" y="25.6" textAnchor="middle" fontSize="7.2" fontWeight="700" fill="#fff" fontFamily="Arial, sans-serif">{label}</text>
    </svg>
  );
}

/** One download button: it opens the two files the estimator can take away. */
export default function DownloadMenu({ onPdf, onExcel }: { onPdf: () => void; onExcel: () => void }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", esc);
    return () => { window.removeEventListener("pointerdown", close); window.removeEventListener("keydown", esc); };
  }, [open]);
  return (
    <div className="dl" ref={box}>
      <button type="button" className="dl-btn" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <Icon name="download" size={15} /> Download
      </button>
      {open && (
        <div className="dl-pop" role="menu">
          <button type="button" role="menuitem" onClick={() => { setOpen(false); onPdf(); }}>
            <FileBadge label="PDF" color="#d93025" />
            <span><b>Annotated PDF</b><small>Plans with every traced wall marked</small></span>
          </button>
          <button type="button" role="menuitem" onClick={() => { setOpen(false); onExcel(); }}>
            <FileBadge label="XLS" color="#1e8e3e" />
            <span><b>Excel sheet</b><small>All data: walls, areas, materials, totals</small></span>
          </button>
        </div>
      )}
    </div>
  );
}
