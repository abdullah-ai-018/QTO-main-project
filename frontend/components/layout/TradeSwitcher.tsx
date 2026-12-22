"use client";

import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import { usePopup } from "@/lib/popup";
import { type TradeInfo } from "@/lib/trades";
import "./trade-switcher.css";

interface Props {
  /** The trades this job was bid on. One trade: the picker shows it as a plain label, with nothing to choose. */
  trades: TradeInfo[];
  current: string;
  onPick: (key: string) => void;
  /** Opens the dialog that changes which trades the job is bid on. Left out where the job cannot be edited. */
  onEdit?: () => void;
}

/**
 * "Choose your trade": a small box on the project page that drops down the trades THIS job was bid on.
 *
 * It belongs on the project page alone. Each trade's plan screen is rendered and measured for that trade, so a sheet
 * cannot be switched to another trade while it is open: the estimator goes back to the project and picks again. That
 * is why the plan screen has no picker at all.
 */
export default function TradeSwitcher({ trades, current, onPick, onEdit }: Props) {
  const [open, setOpen] = useState(false);
  const now = trades.find((t) => t.key === current) || trades[0] || null;

  if (!trades.length) return null;

  if (trades.length === 1 && !onEdit) {
    return <span className="tsw-only" title="The only trade this job is bid on">{trades[0].label}</span>;
  }

  return (
    <div className="tsw">
      <button type="button" className="tsw-btn" aria-haspopup="listbox" aria-expanded={open}
        onClick={() => setOpen((o) => !o)}>
        <span className="tsw-label">Trade</span>
        <b>{now ? now.label : "Choose your trade"}</b>
        <i className="tsw-chev" aria-hidden="true" />
      </button>

      {open && <TradeMenu trades={trades} current={current} onPick={onPick} onEdit={onEdit} onClose={() => setOpen(false)} />}
    </div>
  );
}

/** Mounted only while open: the popup hook takes Escape for itself, which a closed menu must never do. */
function TradeMenu({ trades, current, onPick, onEdit, onClose }: Props & { onClose: () => void }) {
  const box = usePopup<HTMLDivElement>(onClose);

  useEffect(() => {
    const outside = (e: PointerEvent) => {
      // the button that opened the menu is inside .tsw too, and closes it itself
      if (!box.current?.parentElement?.contains(e.target as Node)) onClose();
    };
    window.addEventListener("pointerdown", outside);
    return () => window.removeEventListener("pointerdown", outside);
  }, [box, onClose]);

  return (
    <div className="tsw-menu" ref={box} tabIndex={-1} role="listbox" aria-label="Trade">
      {trades.map((t) => {
        const on = t.key === current;
        const planned = t.status === "planned";
        return (
          <button key={t.key} type="button" role="option" aria-selected={on} disabled={planned}
            className={`tsw-item${on ? " on" : ""}`}
            title={planned ? `${t.label} is not built yet` : `Work this job in ${t.label.toLowerCase()}`}
            onClick={() => { onClose(); onPick(t.key); }}>
            <span>{t.label}</span>
            {planned ? <small>not built yet</small> : on && <Icon name="check" size={14} />}
          </button>
        );
      })}
      {onEdit && (
        <button type="button" className="tsw-edit" onClick={() => { onClose(); onEdit(); }}>
          Change which trades this job is bid on
        </button>
      )}
    </div>
  );
}
