"use client";

import { useEffect, useRef, useState } from "react";
import { STATUS } from "@/lib/format";
import type { Project } from "@/lib/types";
import type { Day } from "./data";

/** A number that counts up when it first shows. */
export function CountUp({ value }: { value?: number }) {
  const [shown, setShown] = useState(0);
  useEffect(() => {
    if (value === undefined) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) { setShown(value); return; }
    let frame = 0;
    const start = performance.now();
    const tick = (now: number) => {
      const k = Math.min(1, (now - start) / 1200);
      setShown(Math.round(value * (1 - Math.pow(1 - k, 3))));
      if (k < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return <>{value === undefined ? "–" : shown.toLocaleString()}</>;
}

const SERIES = [
  { key: "marks", label: "Wall tags found", color: "#fce011" },
  { key: "sheets", label: "Sheets added", color: "#f4f4f5" },
  { key: "walls", label: "Walls traced", color: "#7dd3fc" },
] as const;
const RANGES = [7, 14, 30] as const;
const H = 200;
const PAD = 12;

const shortDate = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });

/** Smooth lines of the last days of work, drawn in as they appear, with the values of the day under the pointer. */
export function ActivityChart({ days }: { days: Day[] }) {
  const [range, setRange] = useState<(typeof RANGES)[number]>(30);
  const [width, setWidth] = useState(0);
  const [hover, setHover] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!box.current) return;
    const watch = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    watch.observe(box.current);
    return () => watch.disconnect();
  }, []);

  const shown = days.slice(-range);
  const max = Math.max(1, ...shown.flatMap((d) => SERIES.map((s) => d[s.key])));
  const x = (i: number) => PAD + (i * (width - PAD * 2)) / Math.max(1, shown.length - 1);
  const y = (v: number) => H - PAD - (v / max) * (H - PAD * 2);
  const path = (key: (typeof SERIES)[number]["key"]) =>
    shown.map((d, i) => {
      if (!i) return `M${x(0)} ${y(d[key])}`;
      const mid = (x(i - 1) + x(i)) / 2;
      return `C${mid} ${y(shown[i - 1][key])} ${mid} ${y(d[key])} ${x(i)} ${y(d[key])}`;
    }).join(" ");
  const at = hover === null ? null : shown[hover];

  return (
    <section className="dx-card dx-glass dx-activity" aria-label="Work over time">
      <header className="dx-cardhead">
        <h3>Work over time</h3>
        <div className="dx-seg" role="group" aria-label="Range">
          <span className="dx-seg-pill" style={{ transform: `translateX(${RANGES.indexOf(range) * 100}%)` }} />
          {RANGES.map((r) => (
            <button key={r} type="button" className={r === range ? "on" : ""} onClick={() => { setRange(r); setHover(null); }}>
              {r}D
            </button>
          ))}
        </div>
      </header>
      <div className="dx-legend">
        {SERIES.map((s) => (
          <span key={s.key}>
            <small><i style={{ background: s.color }} />{s.label}</small>
            <b><CountUp value={shown.reduce((n, d) => n + d[s.key], 0)} /></b>
          </span>
        ))}
      </div>
      <div ref={box} className="dx-plot" onPointerLeave={() => setHover(null)}
        onPointerMove={(e) => {
          const left = e.clientX - e.currentTarget.getBoundingClientRect().left;
          const i = Math.round(((left - PAD) / Math.max(1, width - PAD * 2)) * (shown.length - 1));
          setHover(Math.max(0, Math.min(shown.length - 1, i)));
        }}>
        {width > 0 && shown.length > 0 && (
          <svg key={range} width={width} height={H} aria-hidden="true">
            <defs>
              <linearGradient id="dx-fill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#fce011" stopOpacity=".32" />
                <stop offset="100%" stopColor="#fce011" stopOpacity="0" />
              </linearGradient>
            </defs>
            {shown.map((d, i) => <line key={d.date} className="dx-rule" x1={x(i)} x2={x(i)} y1={PAD} y2={H - PAD} />)}
            <path className="dx-area" d={`${path("marks")} L${x(shown.length - 1)} ${H - PAD} L${x(0)} ${H - PAD} Z`} fill="url(#dx-fill)" />
            {SERIES.map((s, i) => (
              <path key={s.key} className="dx-line" pathLength={1} d={path(s.key)} stroke={s.color} style={{ animationDelay: `${i * 0.18}s` }} />
            ))}
            {at && hover !== null && (
              <>
                <line className="dx-cursor" x1={x(hover)} x2={x(hover)} y1={0} y2={H} />
                {SERIES.map((s) => <circle key={s.key} cx={x(hover)} cy={y(at[s.key])} r="4" fill={s.color} />)}
              </>
            )}
          </svg>
        )}
        {at && hover !== null && (
          <div className="dx-tip" style={{ left: Math.min(Math.max(x(hover), 90), width - 90) }}>
            <b>{shortDate(at.date)}</b>
            {SERIES.map((s) => <span key={s.key}><i style={{ background: s.color }} />{s.label}<em>{at[s.key]}</em></span>)}
          </div>
        )}
      </div>
      <footer className="dx-axis">
        {shown.length > 0 && <><span>{shortDate(shown[0].date)}</span><span>{shortDate(shown[Math.floor((shown.length - 1) / 2)].date)}</span><span>{shortDate(shown[shown.length - 1].date)}</span></>}
      </footer>
    </section>
  );
}

const TICKS = 44;

/** Dial of ticks that light one after another up to the share of floor plans whose scale is verified. */
export function ScaleGauge({ verified, plans, dueSoon }: { verified: number; plans: number; dueSoon: number }) {
  const share = plans ? verified / plans : 0;
  const lit = Math.round(share * TICKS);
  return (
    <section className="dx-card dx-glass dx-gaugecard" aria-label="Verified scales">
      <header className="dx-cardhead"><h3>Scales verified</h3></header>
      <div className="dx-gauge">
        <svg viewBox="0 0 220 130" role="img" aria-label={`${Math.round(share * 100)} percent of floor plans have a verified scale`}>
          {Array.from({ length: TICKS }, (_, i) => {
            const angle = Math.PI * (1 - i / (TICKS - 1));
            const px = (r: number) => 110 + r * Math.cos(angle);
            const py = (r: number) => 116 - r * Math.sin(angle);
            return <line key={i} className={`dx-tick ${i < lit ? "lit" : ""}`} style={{ animationDelay: `${i * 22}ms` }}
              x1={px(76)} y1={py(76)} x2={px(100)} y2={py(100)} />;
          })}
        </svg>
        <p className="dx-gaugeval"><b><CountUp value={Math.round(share * 100)} /></b>%</p>
        <p className="dx-gaugesub">{verified} of {plans} floor plans</p>
      </div>
      <div className="dx-gaugefoot">
        <span><b><CountUp value={Math.max(0, plans - verified)} /></b>scales left to verify</span>
        <span><b><CountUp value={dueSoon} /></b>bids due within 7 days</span>
      </div>
    </section>
  );
}

const STEPS = 14;

/** Bids by status as columns of small bars that stack up. */
export function Pipeline({ projects, onPick }: { projects: Project[]; onPick: (status: string) => void }) {
  const counts = Object.keys(STATUS).map((key) => ({ key, label: STATUS[key].label, n: projects.filter((p) => p.status === key).length }));
  const max = Math.max(1, ...counts.map((c) => c.n));
  return (
    <section className="dx-card dx-glass dx-pipecard" aria-label="Bid pipeline">
      <header className="dx-cardhead"><h3>Bid pipeline</h3><small>{projects.length} projects by stage</small></header>
      <div className="dx-pipe">
        {counts.map((c, col) => {
          const lit = c.n ? Math.max(1, Math.round((c.n / max) * STEPS)) : 0;
          return (
            <button key={c.key} type="button" className={`dx-col ${c.key}`} onClick={() => onPick(c.key)} title={`${c.label}: ${c.n}`}>
              <span className="dx-stack">
                {Array.from({ length: STEPS }, (_, i) => (
                  <i key={i} className={i < lit ? "lit" : ""} style={{ animationDelay: `${col * 80 + i * 35}ms` }} />
                ))}
              </span>
              <small>{c.label}</small>
              <b><CountUp value={c.n} /></b>
            </button>
          );
        })}
      </div>
    </section>
  );
}
