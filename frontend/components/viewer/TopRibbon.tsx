"use client";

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
}

/** The menu row of the viewer: one tab per menu, the active one's ribbon is shown under it. Scrolls sideways when narrow. */
export function MenuTabs({ tabs, active, onPick }: { tabs: string[]; active: string; onPick: (name: string) => void }) {
  return (
    <div className="vt-tabs" role="tablist" aria-label="Menus">
      {tabs.map((name) => (
        <button key={name} type="button" role="tab" id={`menu-${name}`} aria-selected={active === name}
          aria-controls="viewer-ribbon" className="vt-tab" onClick={() => onPick(name)}>
          {name}
        </button>
      ))}
    </div>
  );
}

/**
 * The ribbon of the open menu, like the ribbon of an estimating program: each group labelled and every button visible
 * in one line. On a narrow screen the line scrolls sideways.
 */
export default function TopRibbon({ groups, labelledBy }: { groups: RibbonGroup[]; labelledBy?: string }) {
  return (
    <nav id="viewer-ribbon" className="ribbon" aria-label="Ribbon" aria-labelledby={labelledBy}>
      {groups.map((g) => (
        <div key={g.name} className="rib-group" role="group" aria-label={g.name}>
          <div className="rib-buttons">
            {g.actions.map((a) => (
              <button key={a.id} type="button" className={`rib-btn ${a.on ? "on" : ""}`} aria-pressed={a.on === undefined ? undefined : a.on}
                disabled={a.disabled} onClick={a.run} aria-label={a.key ? `${a.label} (${a.key})` : a.label}
                title={a.key ? `${a.hint} · ${a.key}` : a.hint}>
                <Icon name={a.icon} size={20} />
                <span className="rib-label">{a.label}</span>
              </button>
            ))}
          </div>
          <span className="rib-name">{g.name}</span>
        </div>
      ))}
    </nav>
  );
}
