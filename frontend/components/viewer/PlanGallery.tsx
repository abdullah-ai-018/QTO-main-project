"use client";

import { useEffect, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";
import { useAuthedImage } from "@/lib/api";
import { usePopup } from "@/lib/popup";
import type { Sheet } from "@/lib/types";
import { addTab } from "./SheetTabs";

const words = (type: string | null) => (type ? type.replace(/_/g, " ") : "");

/** All the plans of the project, taking the place of the tool dock: small pictures with their number, name and scale. */
export default function PlanGallery({ sheets, currentId, projectId, onClose }: {
  sheets: Sheet[]; currentId: string; projectId: string; onClose: () => void;
}) {
  const box = usePopup<HTMLDivElement>(onClose);
  const [find, setFind] = useState("");
  useEffect(() => {
    const away = (e: PointerEvent) => {
      const target = e.target as HTMLElement | null;
      if (!box.current?.contains(target) && !target?.closest?.(".toolrail, .zoombar, .mb")) onClose();
    };
    window.addEventListener("pointerdown", away);
    return () => window.removeEventListener("pointerdown", away);
  }, [onClose, box]);
  const term = find.trim().toLowerCase();
  const shown = term ? sheets.filter((s) => `${s.number} ${s.title || ""} ${words(s.sheet_type)}`.toLowerCase().includes(term)) : sheets;
  return (
    <div className="gallery" ref={box} tabIndex={-1} role="dialog" aria-label="All plans" data-modal>
      <div className="gallery-head">
        <b>All plans</b><span>{shown.length === sheets.length ? sheets.length : `${shown.length} of ${sheets.length}`}</span>
        <button type="button" className="side-min" onClick={onClose} aria-label="Close the gallery" title="Close (Esc)"><Icon name="close" size={15} /></button>
      </div>
      <label className="gallery-find">
        <Icon name="search" size={14} />
        <input type="search" placeholder="Find a plan by number or name" value={find} onChange={(e) => setFind(e.target.value)} aria-label="Find a plan" />
      </label>
      <div className="gallery-grid">
        {shown.map((s, i) => (
          <Thumb key={s.id} sheet={s} order={i} on={s.id === currentId} href={`/projects/${projectId}/sheets/${s.id}`}
            onOpen={() => addTab(projectId, { sheetId: s.id, label: `${s.number} ${s.title || ""}`.trim() })} />
        ))}
        {shown.length === 0 && <p className="xs muted" style={{ gridColumn: "1 / -1", margin: 0 }}>{sheets.length ? "No plan matches." : "This project has no plans yet."}</p>}
      </div>
    </div>
  );
}

function Thumb({ sheet, order, on, href, onOpen }: { sheet: Sheet; order: number; on: boolean; href: string; onOpen: () => void }) {
  const ref = useRef<HTMLAnchorElement>(null);
  const [near, setNear] = useState(false); // a picture is fetched only when its card is about to be seen
  const url = useAuthedImage(near ? `/sheets/${sheet.id}/thumbnail` : null);
  useEffect(() => {
    const el = ref.current;
    if (!el || near) return;
    const seen = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) setNear(true); }, { rootMargin: "200px" });
    seen.observe(el);
    return () => seen.disconnect();
  }, [near]);
  // Bring the plan on screen into view by scrolling the list only (scrollIntoView would move the whole viewer too).
  useEffect(() => {
    const el = ref.current, list = el?.parentElement;
    if (on && el && list) list.scrollTop += el.getBoundingClientRect().top - list.getBoundingClientRect().top - (list.clientHeight - el.clientHeight) / 2;
  }, [on]);
  return (
    <a ref={ref} href={href} onClick={onOpen} className={on ? "on" : ""} aria-current={on ? "page" : undefined}
      title={`${sheet.number} ${sheet.title}`} style={{ animationDelay: `${Math.min(order, 24) * 35}ms` }}>
      {url ? <img src={url} alt="" /> : <span className="ph" />}
      <span className="lbl">{sheet.number}</span>
      <span className="gl-title">{sheet.title}</span>
      <span className="gl-meta">{[words(sheet.sheet_type), sheet.scale_text].filter(Boolean).join(" · ")}</span>
    </a>
  );
}
