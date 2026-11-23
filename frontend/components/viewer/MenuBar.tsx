"use client";

import { useEffect, useRef, useState } from "react";

export interface MenuItem {
  label: string;
  shortcut?: string;
  onClick?: () => void;
  disabled?: boolean;
  checked?: boolean;
  href?: string;
  divider?: boolean;
}
export interface Menu {
  name: string;
  items: MenuItem[];
}

/** A drawing-program style menu bar: File, Edit, Object, Select, View, Window, Help. */
export default function MenuBar({ menus }: { menus: Menu[] }) {
  const [open, setOpen] = useState<string | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(null); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(null); };
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", esc);
    return () => { window.removeEventListener("pointerdown", away); window.removeEventListener("keydown", esc); };
  }, [open]);
  return (
    <div className="menubar" ref={ref} role="menubar">
      {menus.map((m) => (
        <div key={m.name} className="menu">
          <button type="button" role="menuitem" aria-haspopup="menu" aria-expanded={open === m.name}
            className={open === m.name ? "on" : ""} onClick={() => setOpen(open === m.name ? null : m.name)}
            onMouseEnter={() => { if (open) setOpen(m.name); }}>{m.name}</button>
          {open === m.name && (
            <div className="menu-pop" role="menu">
              {m.items.map((it, i) => it.divider ? <hr key={i} /> : it.href ? (
                <a key={it.label} role="menuitem" href={it.href} onClick={() => setOpen(null)}>{it.label}</a>
              ) : (
                <button key={it.label} type="button" role="menuitem" disabled={it.disabled}
                  onClick={() => { setOpen(null); it.onClick?.(); }}>
                  <span>{it.checked !== undefined ? (it.checked ? "✓ " : "   ") : ""}{it.label}</span>
                  {it.shortcut && <kbd>{it.shortcut}</kbd>}
                </button>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
