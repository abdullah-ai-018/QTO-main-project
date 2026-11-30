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

/**
 * The top ribbon, like the menu ribbon of an estimating program: scale, measuring, zoom, navigation and undo, each
 * group labelled and every button visible in one line. On a narrow screen the line scrolls sideways.
 */
export default function TopRibbon({ groups }: { groups: RibbonGroup[] }) {
  return (
    <nav className="ribbon" aria-label="Scale, measure and view">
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
