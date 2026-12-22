"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";
import { api } from "@/lib/api";
import { sheetHref, useTrade } from "@/lib/routes";
import type { Project, Sheet } from "@/lib/types";
import type { OpenTab } from "./SheetTabs";
import type { RibbonAction } from "./TopRibbon";

type Menu = "project" | "save" | "export" | null;

/**
 * The bar under the header: the open plans as tabs (+ opens another), the project and the plan it shows, then
 * auto-save, undo and redo, Share (copies this plan's link) and Export.
 */
export default function PlanBar({ projectId, sheet, activeId, tabs, onClose, onAddPlan, canUndo, canRedo, onUndo, onRedo,
  onShare, exports, clean, onClean }: {
  projectId: string;
  sheet: Sheet | null;
  activeId: string;
  tabs: OpenTab[];
  onClose: (sheetId: string) => void;
  onAddPlan: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onUndo: () => void;
  onRedo: () => void;
  onShare: () => void;
  exports: RibbonAction[];
  /** Test: show the plan alone on white, without the title block and side notes. */
  clean?: boolean;
  onClean?: () => void;
}) {
  const trade = useTrade();
  const router = useRouter();
  const [project, setProject] = useState<Project | null>(null);
  const [open, setOpen] = useState<Menu>(null);
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let live = true;
    api<Project>(`/projects/${projectId}`).then((p) => { if (live) setProject(p); }).catch(() => undefined);
    return () => { live = false; };
  }, [projectId]);

  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(null); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(null); };
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", esc);
    return () => { window.removeEventListener("pointerdown", away); window.removeEventListener("keydown", esc); };
  }, [open]);

  const toggle = (menu: Menu) => setOpen((v) => (v === menu ? null : menu));
  const go = (href: string) => { setOpen(null); router.push(href); };
  const plan = sheet ? [sheet.number, sheet.title].filter(Boolean).join(" – ") : "";

  return (
    <div className="sheet-tabs pb" ref={root}>
      <nav className="pb-tabs" aria-label="Open plans">
        {tabs.map((t) => {
          const on = t.sheetId === activeId;
          const short = t.label.split(/\s+/)[0] || "Plan";
          return (
            <div key={t.sheetId} className={`pb-tab ${on ? "on" : ""}`}>
              <Link href={sheetHref(projectId, t.sheetId, trade)} aria-current={on ? "page" : undefined} title={t.label}>
                {short}
              </Link>
              <button type="button" className="pb-x" onClick={() => onClose(t.sheetId)} aria-label={`Close ${t.label}`} title="Close this plan">
                <Icon name="close" size={12} />
              </button>
            </div>
          );
        })}
        <button type="button" className="pb-icon" onClick={onAddPlan} title="Open another plan" aria-label="Open another plan">
          <Icon name="plus" size={16} />
        </button>
      </nav>

      <div className="pb-crumbs">
        <span className="pb-sep" aria-hidden="true" />
        <div className="pb-menu">
          <button type="button" className="pb-crumb" aria-haspopup="menu" aria-expanded={open === "project"} onClick={() => toggle("project")}
            title={project?.name || "Project"}>
            <Icon name="folder" size={15} />
            <span>{project?.name || "Project"}</span>
            <i className="mb-chev" aria-hidden="true" />
          </button>
          {open === "project" && (
            <div className="pb-pop" role="menu">
              <button type="button" role="menuitem" onClick={() => go(`/projects/${projectId}`)}><Icon name="back" size={15} />Project page</button>
              {trade === "drywall" && <button type="button" role="menuitem" onClick={() => go(`/projects/${projectId}?tab=conditions`)}><Icon name="layers" size={15} />Wall types and conditions</button>}
              <button type="button" role="menuitem" onClick={() => go("/projects")}><Icon name="folder" size={15} />All projects</button>
            </div>
          )}
        </div>
        <span className="pb-slash" aria-hidden="true">/</span>
        <span className="pb-plan" title={plan}>{plan}</span>
      </div>

      <div className="pb-right">
        <div className="pb-menu">
          <button type="button" className="pb-save" aria-haspopup="dialog" aria-expanded={open === "save"} onClick={() => toggle("save")}>
            <Icon name="check" size={15} />
            <span>Auto-save</span>
            <i className="mb-chev" aria-hidden="true" />
          </button>
          {open === "save" && (
            <div className="pb-pop pb-note" role="dialog" aria-label="Auto-save">
              <b>Saved automatically</b>
              <p>Every trace, height, mark and markup is saved on the server the moment you make it. There is nothing to save by hand.</p>
            </div>
          )}
        </div>
        {onClean && (
          <button type="button" className={`pb-save pb-clean ${clean ? "on" : ""}`} onClick={onClean} aria-pressed={!!clean}
            title="Show only the plan: the title block, side notes and paper tint are removed">
            <Icon name="eye" size={15} />
            <span>{clean ? "Original" : "Clean view"}</span>
          </button>
        )}
        <button type="button" className="pb-icon" disabled={!canUndo} onClick={onUndo} title={canUndo ? "Undo (Ctrl+Z)" : "Nothing to undo"} aria-label="Undo">
          <Icon name="undo" size={16} />
        </button>
        <button type="button" className="pb-icon" disabled={!canRedo} onClick={onRedo} title={canRedo ? "Redo (Ctrl+Shift+Z)" : "Nothing to redo"} aria-label="Redo">
          <Icon name="redo" size={16} />
        </button>
        <button type="button" className="pb-share" onClick={onShare} title="Copy a link to this plan for the people of this project">
          <Icon name="send" size={15} />
          <span>Share</span>
        </button>
        <div className="pb-menu">
          <button type="button" className="pb-export" aria-haspopup="menu" aria-expanded={open === "export"} onClick={() => toggle("export")}>
            <Icon name="download" size={15} />
            <span>Export</span>
            <i className="mb-chev" aria-hidden="true" />
          </button>
          {open === "export" && (
            <div className="pb-pop pb-pop-right" role="menu">
              {exports.map((a) => (
                <button key={a.id} type="button" role="menuitem" title={a.hint} disabled={a.disabled}
                  onClick={() => { setOpen(null); a.run(); }}>
                  <Icon name={a.icon} size={15} />{a.label}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
