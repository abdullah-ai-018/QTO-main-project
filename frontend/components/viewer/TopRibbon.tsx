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

/**
 * One item of the header's menu row. With `groups` it opens a panel of actions; without them it is a plain button
 * that runs `run` (Takeoff, Quantities, Analytics ...).
 */
export interface RibbonTab {
  name: string;
  groups?: RibbonGroup[];
  /** Anything more the menu shows under its buttons. */
  extra?: React.ReactNode;
  /** A plain button: what a click does. */
  run?: () => void;
  /** The page the estimator is on (drawn as the selected pill). */
  current?: boolean;
  /** A pressed toggle (for example the quantity list being open). */
  on?: boolean;
  disabled?: boolean;
  hint?: string;
  /** A menu drawn without its arrow, like the plain buttons beside it. */
  plain?: boolean;
}

const title = (a: RibbonAction) => (a.key ? `${a.hint} · ${a.key}` : a.hint);

/** The header's menu row: menus open a panel of their actions in labelled groups; plain items run at once. */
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
  const tab = tabs.find((t) => t.name === open && t.groups);
  return (
    <div className="mb" ref={root}>
      <nav className="vt-tabs" aria-label="Menus">
        {tabs.map((t) => t.groups ? (
          <button key={t.name} type="button" aria-haspopup="menu" aria-expanded={open === t.name}
            className={`vt-tab ${t.current ? "now" : ""}`} disabled={t.disabled} title={t.hint}
            onClick={() => setOpen((v) => (v === t.name ? null : t.name))}>
            {t.name}{!t.plain && <i className="mb-chev" aria-hidden="true" />}
          </button>
        ) : (
          <button key={t.name} type="button" className={`vt-tab ${t.current ? "now" : ""} ${t.on ? "on" : ""}`}
            aria-current={t.current ? "page" : undefined} aria-pressed={t.on === undefined ? undefined : t.on}
            disabled={t.disabled} title={t.hint} onClick={() => { setOpen(null); t.run?.(); }}>
            {t.name}
          </button>
        ))}
      </nav>
      {tab && (
        <div key={tab.name} className="mb-panel" role="menu" aria-label={tab.name}>
          <div className="mb-groups">
            {tab.groups!.map((g) => (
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
