"use client";

import { useEffect, useMemo, useState } from "react";
import Icon, { type IconName } from "@/components/layout/Icon";
import Calculators from "@/trades/drywall/components/Calculators";
import Questions from "@/components/viewer/Questions";
import { formatQty } from "@/lib/geometry";
import type { Classification, Kind, Sheet, TakeoffItem } from "@/lib/types";

export type LeftTab = "pages" | "layers" | "elements" | "sets";

const TABS: { id: LeftTab; label: string; icon: IconName }[] = [
  { id: "pages", label: "Pages", icon: "page" },
  { id: "layers", label: "Layers", icon: "layers" },
  { id: "elements", label: "Elements", icon: "list" },
  { id: "sets", label: "Sets", icon: "sheets" },
];
const KIND_GROUPS: { kind: Kind; label: string }[] = [
  { kind: "linear", label: "Lines and Walls" },
  { kind: "area", label: "Areas" },
  { kind: "count", label: "Counts" },
];
/** The usual US sheet-number letters (A-101 is architectural). Sheets with another letter keep the letter as the set name. */
const DISCIPLINES: Record<string, string> = {
  A: "Architectural", S: "Structural", M: "Mechanical", E: "Electrical", P: "Plumbing", C: "Civil", L: "Landscape",
  G: "General", I: "Interiors", F: "Fire protection", T: "Telecom", Q: "Equipment",
};
const discipline = (number: string) => {
  const letter = (number.trim().match(/^[A-Za-z]+/)?.[0] || "").toUpperCase();
  if (!letter) return "Other";
  return DISCIPLINES[letter[0]] || letter;
};
const qty = (it: { kind: Kind; quantity: number | null }) => formatQty(it.kind, it.quantity).split("  ")[0];

/**
 * The left side of the viewer: a column of icons (home and the four lists) and the open list. Every row comes from the
 * project: its plans, its wall and area types (layers, with show/hide and lock), what is drawn on this plan, and the plans
 * grouped by discipline.
 */
export default function LeftPanel({ open, onOpen, tab, onTab, sheets, currentId, onOpenPlan, classes, items, hidden, onShow, locks, onLock,
  selectedId, onSelectItem, onHome, onGallery, seed, wallTools = true, words }: {
  open: boolean; onOpen: (open: boolean) => void;
  tab: LeftTab; onTab: (tab: LeftTab) => void;
  sheets: Sheet[]; currentId: string; onOpenPlan: (id: string) => void;
  classes: Classification[]; items: TakeoffItem[];
  hidden: Set<string>; onShow: (ids: string[], show: boolean) => void;
  locks: Set<string>; onLock: (id: string, lock: boolean) => void;
  selectedId: string | null; onSelectItem: (id: string) => void;
  onHome: () => void; onGallery: () => void;
  /** A search typed in the top bar: it fills the list search and opens that list. */
  seed?: { n: number; q: string; tab: LeftTab } | null;
  /** The wall calculators and the open questions, which are drywall's. */
  wallTools?: boolean;
  /** A trade's own words for the line group and for an empty list of layers. */
  words?: { linear: string; empty: string };
}) {
  const kindGroups = words ? KIND_GROUPS.map((g) => (g.kind === "linear" ? { ...g, label: words.linear } : g)) : KIND_GROUPS;
  const [query, setQuery] = useState("");
  const [usedOnly, setUsedOnly] = useState(false);
  const [calc, setCalc] = useState(false);
  const [asking, setAsking] = useState(false);
  const [waiting, setWaiting] = useState(0);
  const projectId = sheets[0]?.project_id || "";
  const [shut, setShut] = useState<Set<string>>(new Set());
  useEffect(() => {
    if (!seed) return;
    setQuery(seed.q);
    onTab(seed.tab);
    onOpen(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seed?.n]);
  const q = query.trim().toLowerCase();
  const has = (...text: (string | null | undefined)[]) => !q || text.some((t) => (t || "").toLowerCase().includes(q));
  const flip = (key: string) => setShut((s) => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n; });

  const usedHere = useMemo(() => new Set(items.map((i) => i.classification_id)), [items]);
  const classById = useMemo(() => new Map(classes.map((c) => [c.id, c])), [classes]);
  const sets = useMemo(() => {
    const groups = new Map<string, Sheet[]>();
    for (const s of sheets) {
      const name = discipline(s.number || "");
      groups.set(name, [...(groups.get(name) || []), s]);
    }
    return [...groups.entries()];
  }, [sheets]);

  const pick = (t: LeftTab) => {
    if (open && tab === t) onOpen(false);
    else { onTab(t); onOpen(true); }
  };

  const sheetRow = (s: Sheet) => (
    <button key={s.id} type="button" className={`lp-row ${s.id === currentId ? "on" : ""}`} onClick={() => onOpenPlan(s.id)}
      aria-current={s.id === currentId ? "page" : undefined} title={`${s.number} ${s.title || ""}`}>
      <Icon name="page" size={14} />
      <b>{s.number || "—"}</b>
      <span>{s.title || ""}</span>
    </button>
  );
  const group = (key: string, label: string, count: number, body: React.ReactNode) => (
    <div key={key} className="lp-group">
      <button type="button" className="lp-group-head" aria-expanded={!shut.has(key)} onClick={() => flip(key)}>
        <i className="lp-caret" aria-hidden="true" />
        <span>{label} ({count})</span>
      </button>
      {!shut.has(key) && body}
    </div>
  );

  let body: React.ReactNode = null;
  if (tab === "pages") {
    const list = sheets.filter((s) => has(s.number, s.title));
    body = list.length ? list.map(sheetRow) : <p className="lp-empty">{sheets.length ? "No plan matches." : "This project has no plans yet."}</p>;
  } else if (tab === "layers") {
    const groups = kindGroups.map((g) => ({
      ...g,
      list: classes.filter((c) => c.kind === g.kind && (!usedOnly || usedHere.has(c.id)) && has(c.name, c.tag)),
    })).filter((g) => g.list.length);
    body = groups.length ? groups.map((g) => group(g.kind, g.label, g.list.length, g.list.map((c) => {
      const shown = !hidden.has(c.id);
      const locked = locks.has(c.id);
      return (
        <div key={c.id} className={`lp-layer ${shown ? "" : "off"}`}>
          <i className="lp-swatch" style={{ background: c.color }} aria-hidden="true" />
          <span title={c.name}>{!words && c.tag && !c.name.startsWith(c.tag) ? `${c.tag} ${c.name}` : c.name}</span>
          <button type="button" className="lp-mini" onClick={() => onShow([c.id], !shown)} aria-pressed={shown}
            title={shown ? "Hide on the plan" : "Show on the plan"} aria-label={`${shown ? "Hide" : "Show"} ${c.name}`}>
            <Icon name={shown ? "eye" : "eyeoff"} size={14} />
          </button>
          <button type="button" className={`lp-mini ${locked ? "on" : ""}`} onClick={() => onLock(c.id, !locked)} aria-pressed={locked}
            title={locked ? "Unlock: its items can be selected and changed again" : "Lock: its items cannot be selected or changed"}
            aria-label={`${locked ? "Unlock" : "Lock"} ${c.name}`}>
            <Icon name={locked ? "lock" : "unlock"} size={14} />
          </button>
        </div>
      );
    }))) : <p className="lp-empty">{classes.length ? "No layer matches." : words?.empty ?? "No wall or area types yet. They come from the legend, or add one with a tool."}</p>;
  } else if (tab === "elements") {
    const list = items.filter((it) => { const c = classById.get(it.classification_id); return has(c?.name, c?.tag, qty(it)); });
    const groups = kindGroups.map((g) => ({ ...g, list: list.filter((i) => i.kind === g.kind) })).filter((g) => g.list.length);
    body = groups.length ? groups.map((g) => group(`e-${g.kind}`, g.label, g.list.length, g.list.map((it) => {
      const c = classById.get(it.classification_id);
      return (
        <button key={it.id} type="button" className={`lp-row lp-el ${it.id === selectedId ? "on" : ""}`} onClick={() => onSelectItem(it.id)}
          disabled={locks.has(it.classification_id)} title={locks.has(it.classification_id) ? "This layer is locked" : "Select it on the plan"}>
          <i className="lp-swatch" style={{ background: c?.color || "#888" }} aria-hidden="true" />
          <span>{(!words && c?.tag) || c?.name || "Item"}</span>
          <b>{qty(it)}</b>
        </button>
      );
    }))) : <p className="lp-empty">{items.length ? "Nothing matches." : "Nothing is drawn on this plan yet."}</p>;
  } else {
    const groups = sets.map(([name, list]) => [name, list.filter((s) => has(s.number, s.title, name))] as const).filter(([, l]) => l.length);
    body = groups.length ? groups.map(([name, list]) => group(`s-${name}`, name, list.length, list.map(sheetRow)))
      : <p className="lp-empty">{sheets.length ? "No plan matches." : "This project has no plans yet."}</p>;
  }

  return (
    <div className={`lp ${open ? "open" : ""}`}>
      <nav className="lp-rail" aria-label="Lists">
        <button type="button" className="lp-ico" onClick={onHome} title="All projects" aria-label="All projects"><Icon name="home" size={18} /></button>
        {TABS.map((t) => (
          <button key={t.id} type="button" className={`lp-ico ${open && tab === t.id ? "on" : ""}`} onClick={() => pick(t.id)}
            aria-pressed={open && tab === t.id} title={t.label} aria-label={t.label}>
            <Icon name={t.icon} size={18} />
          </button>
        ))}
        <span className="lp-rail-gap" />
        <button type="button" className="lp-ico" onClick={onGallery} title="Gallery of all plans" aria-label="Gallery of all plans"><Icon name="fit" size={18} /></button>
        {wallTools && <>
        <button type="button" className={`lp-ico ${calc ? "on" : ""}`} onClick={() => setCalc((v) => !v)} aria-pressed={calc} title="Calculators and estimator rules" aria-label="Calculators"><Icon name="calc" size={18} /></button>
        <button type="button" className={`lp-ico ${asking ? "on" : ""}`} style={{ position: "relative" }} onClick={() => { setAsking((v) => !v); setCalc(false); }} aria-pressed={asking} title="Open questions for this project" aria-label="Open questions">
          <Icon name="bell" size={18} />{waiting > 0 && <span className="lp-badge">{waiting}</span>}
        </button>
        </>}
      </nav>
      {wallTools && projectId && <Questions projectId={projectId} open={asking} onClose={() => setAsking(false)} onOpenPlan={onOpenPlan} onCount={setWaiting} />}
      {wallTools && <Calculators open={calc} onClose={() => setCalc(false)} />}
      {open && (
        <section className="lp-panel" aria-label={TABS.find((t) => t.id === tab)?.label}>
          <div className="lp-tabs" role="tablist">
            {TABS.map((t) => (
              <button key={t.id} type="button" role="tab" aria-selected={tab === t.id} className={tab === t.id ? "on" : ""} onClick={() => onTab(t.id)}>
                {t.label}
              </button>
            ))}
            <button type="button" className="lp-close" onClick={() => onOpen(false)} aria-label="Close the list" title="Close"><Icon name="close" size={14} /></button>
          </div>
          <div className="lp-find">
            <label className="lp-search">
              <Icon name="search" size={14} />
              <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={`Search ${tab}...`} aria-label={`Search ${tab}`} />
            </label>
            {tab === "layers" && (
              <button type="button" className={`lp-mini lp-filter ${usedOnly ? "on" : ""}`} aria-pressed={usedOnly} onClick={() => setUsedOnly((v) => !v)}
                title={usedOnly ? "Show every layer" : "Only the layers drawn on this plan"} aria-label="Only the layers drawn on this plan">
                <Icon name="filter" size={14} />
              </button>
            )}
          </div>
          <div className="lp-list">{body}</div>
        </section>
      )}
    </div>
  );
}
