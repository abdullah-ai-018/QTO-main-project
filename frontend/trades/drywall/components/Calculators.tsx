"use client";

import { useLayoutEffect, useMemo, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";
import { CALCULATORS, GROUPS, RULES, readInput, type CalcDef } from "@/trades/drywall/lib/calculators";
import "@/components/viewer/calculators.css";

/** One open calculator: a window the estimator can move, with the formula, the numbers and the answer. */
function CalcWindow({ def, index, front, onFront, onClose }: { def: CalcDef; index: number; front: boolean; onFront: () => void; onClose: () => void }) {
  const [vals, setVals] = useState<Record<string, string>>(() => Object.fromEntries(def.inputs.map((i) => [i.key, i.def === undefined ? "" : String(i.def)])));
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);
  const win = useRef<HTMLDivElement>(null);
  const drag = useRef<{ dx: number; dy: number } | null>(null);

  // Opens in the middle of the screen (under the top bar), each one a little offset from the one before.
  useLayoutEffect(() => {
    const box = win.current;
    if (!box) return;
    const { offsetWidth: w, offsetHeight: h } = box;
    const shift = (index % 5) * 26;
    setPos({
      x: Math.max(8, Math.round((window.innerWidth - w) / 2) + shift),
      y: Math.max(64, Math.round((window.innerHeight - h) / 2) + shift),
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const parsed = def.inputs.map((i) => [i, readInput(i, vals[i.key] ?? "")] as const);
  const bad = parsed.filter(([, v]) => v === null);
  const out = useMemo(() => (bad.length ? null : def.run(Object.fromEntries(parsed.map(([i, v]) => [i.key, v as number])))),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [vals, def]);

  return (
    <div ref={win} className={`calc-win ${front ? "front" : ""}`} style={pos ? { left: pos.x, top: pos.y } : { left: 0, top: 0, visibility: "hidden" }} role="dialog" aria-label={def.title} onMouseDown={onFront}>
      <header
        onPointerDown={(e) => { if ((e.target as HTMLElement).closest("button")) return; if (!pos) return; drag.current = { dx: e.clientX - pos.x, dy: e.clientY - pos.y }; (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); }}
        onPointerMove={(e) => { if (drag.current) setPos({ x: Math.max(0, e.clientX - drag.current.dx), y: Math.max(0, e.clientY - drag.current.dy) }); }}
        onPointerUp={() => { drag.current = null; }}>
        <strong>{def.title}</strong>
        <button type="button" onClick={onClose} aria-label={`Close ${def.title}`} title="Close"><Icon name="close" size={14} /></button>
      </header>
      <div className="calc-body">
        <p className="calc-formula"><b>Formula</b> {def.formula}</p>
        {def.note && <p className="calc-note">{def.note}</p>}
        <div className="calc-grid">
          {def.inputs.map((i) => {
            const invalid = readInput(i, vals[i.key] ?? "") === null;
            return (
              <label key={i.key} className={invalid ? "bad" : ""}>
                <span>{i.label}{i.unit ? ` (${i.unit})` : ""}</span>
                <input value={vals[i.key] ?? ""} inputMode={i.kind === "len" ? "text" : "decimal"} placeholder={i.hint || ""}
                  onChange={(e) => setVals((v) => ({ ...v, [i.key]: e.target.value }))} aria-invalid={invalid} />
              </label>
            );
          })}
        </div>
        <div className="calc-out" aria-live="polite">
          {out ? out.map((o) => <div key={o.label} className={o.strong ? "strong" : ""}><span>{o.label}</span><b>{o.value}</b></div>)
            : <p className="calc-note">Type a number in every box (a length can be 10'-6", 10 6 or 10.5).</p>}
        </div>
      </div>
    </div>
  );
}

/** A plain calculator that also reads feet and inches: 10'-6" + 3'4" * 2. */
function QuickCalc() {
  const [text, setText] = useState("");
  const answer = useMemo(() => {
    const src = text.trim();
    if (!src) return null;
    // feet-inches such as 10'-6" or 10'6 become inches so + - * / work on them; the answer is shown in both forms
    const inches = src.replace(/(\d+(?:\.\d+)?)\s*'\s*-?\s*(\d+(?:\.\d+)?)?\s*(?:")?/g, (_m, f, i) => `(${Number(f) * 12 + Number(i || 0)})`);
    if (!/^[\d\s+\-*/().]+$/.test(inches)) return "Use numbers and + - * / ( ) only.";
    try {
      const v = Function(`"use strict"; return (${inches});`)();
      if (typeof v !== "number" || !Number.isFinite(v)) return "-";
      const feet = v / 12;
      return /'/.test(src) ? `${+v.toFixed(4)} in  =  ${+feet.toFixed(4)} ft` : String(+v.toFixed(6));
    } catch { return "Not a valid sum."; }
  }, [text]);
  return (
    <div className="calc-quick">
      <input value={text} onChange={(e) => setText(e.target.value)} placeholder={`10'-6" + 3'4" * 2   or   12 * 9.5 / 2`} aria-label="Quick calculator" />
      <output>{answer ?? "="}</output>
    </div>
  );
}

/** The calculators of the left rail: a list of groups, and any number of calculators open at once. */
export default function Calculators({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [openIds, setOpenIds] = useState<string[]>([]);
  const [front, setFront] = useState<string>("");
  const [query, setQuery] = useState("");
  const [shut, setShut] = useState<Set<string>>(new Set());
  const [rules, setRules] = useState(false);

  const q = query.trim().toLowerCase();
  const list = CALCULATORS.filter((c) => !q || `${c.title} ${c.group} ${c.formula}`.toLowerCase().includes(q));
  const launch = (id: string) => { setOpenIds((xs) => (xs.includes(id) ? xs : [...xs, id])); setFront(id); };

  return (
    <>
      {open && (
        <section className="calc-panel" aria-label="Calculators">
          <header><strong>Calculators</strong><button type="button" onClick={onClose} aria-label="Close the calculators" title="Close"><Icon name="close" size={14} /></button></header>
          <QuickCalc />
          <label className="calc-search"><Icon name="search" size={14} /><input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search calculators..." aria-label="Search calculators" /></label>
          <div className="calc-list">
            {GROUPS.map((g) => {
              const rows = list.filter((c) => c.group === g);
              if (!rows.length) return null;
              const closed = shut.has(g) && !q;
              return (
                <div key={g} className="calc-group">
                  <button type="button" className="calc-gh" aria-expanded={!closed}
                    onClick={() => setShut((s) => { const n = new Set(s); n.has(g) ? n.delete(g) : n.add(g); return n; })}>
                    <span>{g}</span><em>{rows.length}</em>
                  </button>
                  {!closed && rows.map((c) => (
                    <button key={c.id} type="button" className={`calc-row ${openIds.includes(c.id) ? "on" : ""}`} onClick={() => launch(c.id)} title={c.formula} aria-label={c.title}>{c.title}</button>
                  ))}
                </div>
              );
            })}
            {!list.length && <p className="calc-note">No calculator matches.</p>}
            <div className="calc-group">
              <button type="button" className="calc-gh" aria-expanded={rules} onClick={() => setRules((v) => !v)}><span>Estimator rules</span><em>{RULES.length}</em></button>
              {rules && <ol className="calc-rules">{RULES.map((r) => <li key={r}>{r}</li>)}</ol>}
            </div>
          </div>
          <p className="calc-foot">Defaults are common practice, not a spec: change every number to your own job.</p>
        </section>
      )}
      {openIds.map((id, n) => {
        const def = CALCULATORS.find((c) => c.id === id);
        return def ? <CalcWindow key={id} def={def} index={n} front={front === id} onFront={() => setFront(id)}
          onClose={() => setOpenIds((xs) => xs.filter((x) => x !== id))} /> : null;
      })}
    </>
  );
}
