"use client";

import { useEffect, useRef, useState } from "react";
import Icon, { type IconName } from "@/components/layout/Icon";

export interface RibbonAction {
  id: string;
  label: string;
  key?: string;
  icon: IconName;
  hint: string;
  on?: boolean;
  disabled?: boolean;
  run: () => void;
}

export interface RibbonGroup {
  name: string;
  actions: RibbonAction[];
}

export interface RibbonTab {
  name: string;
  groups: RibbonGroup[];
  /** Anything more the menu shows under its buttons. */
  extra?: React.ReactNode;
}

const title = (a: RibbonAction) => (a.key ? `${a.hint} · ${a.key}` : a.hint);

/** The menus of the viewer's top bar: each opens a glass panel of its actions, in labelled groups. */
export function MenuBar({ tabs }: { tabs: RibbonTab[] }) {
  const [open, setOpen] = useState<string | null>(null);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(null); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(null); };
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", esc);
    return () => { window.removeEventListener("pointerdown", away); window.removeEventListener("keydown", esc); };
  }, [open]);
  const tab = tabs.find((t) => t.name === open);
  return (
    <div className="mb" ref={root}>
      <div className="vt-tabs" role="tablist" aria-label="Menus">
        {tabs.map((t) => (
          <button key={t.name} type="button" role="tab" aria-selected={open === t.name} aria-expanded={open === t.name}
            className="vt-tab" onClick={() => setOpen((v) => (v === t.name ? null : t.name))}>
            {t.name} <i className="mb-chev" aria-hidden="true" />
          </button>
        ))}
      </div>
      {tab && (
        <div key={tab.name} className="mb-panel" role="menu" aria-label={tab.name}>
          <div className="mb-groups">
            {tab.groups.map((g) => (
              <div key={g.name} className="mb-group" role="group" aria-label={g.name}>
                <span className="mb-name">{g.name}</span>
                {g.actions.map((a) => (
                  <button key={a.id} type="button" role="menuitem" className={`mb-item ${a.on ? "on" : ""}`} disabled={a.disabled}
                    title={title(a)} onClick={() => { setOpen(null); a.run(); }}>
                    <Icon name={a.icon} size={16} />
                    <span>{a.label}</span>
                    {a.key && <kbd>{a.key.toUpperCase()}</kbd>}
                  </button>
                ))}
              </div>
            ))}
          </div>
          {tab.extra}
        </div>
      )}
    </div>
  );
}

/** The measuring tools kept beside the menus, small. */
export function QuickTools({ actions }: { actions: RibbonAction[] }) {
  return (
    <div className="qt" role="toolbar" aria-label="Measure">
      {actions.map((a) => (
        <button key={a.id} type="button" className={`qt-btn ${a.on ? "on" : ""}`} aria-pressed={a.on === undefined ? undefined : a.on}
          disabled={a.disabled} onClick={a.run} title={title(a)} aria-label={a.key ? `${a.label} (${a.key})` : a.label}>
          <Icon name={a.icon} size={16} />
          <span>{a.label}</span>
        </button>
      ))}
    </div>
  );
}
