"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import Icon, { type IconName } from "@/components/layout/Icon";

export type MenuEntry =
  | { divider: true }
  | { label: string; icon?: IconName; shortcut?: string; hint?: string; disabled?: boolean; danger?: boolean; onClick: () => void };

/** A right-click menu: grouped actions with icons and shortcuts, kept inside the window, closed by Escape or a click away. */
export default function ContextMenu({ x, y, entries, onClose }: { x: number; y: number; entries: MenuEntry[]; onClose: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState({ left: x, top: y });
  useLayoutEffect(() => {
    const r = box.current?.getBoundingClientRect();
    if (!r) return;
    setPos({ left: Math.max(8, Math.min(x, window.innerWidth - r.width - 8)), top: Math.max(8, Math.min(y, window.innerHeight - r.height - 8)) });
  }, [x, y, entries.length]);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const away = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) close.current(); };
    // Capture phase, and the event stops here: while the menu is open Escape is the menu's, not the viewer's.
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      close.current();
    };
    const blur = () => close.current();
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", key, true);
    window.addEventListener("blur", blur);
    return () => { window.removeEventListener("pointerdown", away); window.removeEventListener("keydown", key, true); window.removeEventListener("blur", blur); };
  }, []);
  useEffect(() => { box.current?.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus(); }, []);
  return (
    <div className="cm" ref={box} role="menu" style={pos} onContextMenu={(e) => e.preventDefault()}>
      {entries.map((entry, i) => "divider" in entry ? <hr key={i} /> : (
        <button key={entry.label} type="button" role="menuitem" disabled={entry.disabled} className={entry.danger ? "danger" : ""}
          title={entry.hint} onClick={() => { onClose(); entry.onClick(); }}>
          <span className="cm-ic">{entry.icon ? <Icon name={entry.icon} size={15} /> : null}</span>
          <span className="cm-label">{entry.label}</span>
          {entry.shortcut && <kbd>{entry.shortcut}</kbd>}
        </button>
      ))}
    </div>
  );
}
