import "./site.css";

/** One floor plan: its walls (drawn faint), the runs that get traced in yellow, and where the wall tags sit. */
const PLAN_A = {
  walls: [
    "M0 0H520V360H0Z", "M180 0V140M180 200V360", "M180 170H300M360 170H520", "M340 0V110", "M0 220H110M170 220H180",
    "M340 170V260M340 320V360",
  ],
  doors: ["M180 140A60 60 0 0 1 240 200H180", "M300 170A60 60 0 0 1 360 110V170", "M110 220A60 60 0 0 1 170 160V220"],
  traced: ["M180 0V140", "M180 170H300", "M340 170V260"],
  tags: [{ x: 214, y: 70, text: "A" }, { x: 240, y: 140, text: "B" }, { x: 376, y: 214, text: "C" }],
};
const PLAN_B = {
  walls: ["M0 0H360V420H0Z", "M0 150H130M190 150H360", "M150 150V300M150 360V420", "M150 280H360", "M250 0V90"],
  doors: ["M130 150A60 60 0 0 0 190 210V150", "M150 300A60 60 0 0 1 210 360H150"],
  traced: ["M190 150H360", "M150 280H360", "M250 0V90"],
  tags: [{ x: 290, y: 124, text: "B" }, { x: 250, y: 310, text: "A" }],
};

function Plan({ plan, x, y, delay }: { plan: typeof PLAN_A; x: number; y: number; delay: number }) {
  const at = (seconds: number) => ({ animationDelay: `${delay + seconds}s` });
  return (
    <g transform={`translate(${x} ${y})`}>
      {plan.walls.map((d, i) => <path key={d} className="bp-wall" style={at(i * 0.35)} pathLength={1} d={d} />)}
      {plan.doors.map((d, i) => <path key={d} className="bp-door" style={at(2.4 + i * 0.25)} d={d} />)}
      {plan.traced.map((d, i) => <path key={d} className="bp-trace" style={at(4 + i * 1.3)} pathLength={1} d={d} />)}
      {plan.tags.map((t, i) => (
        <g key={`${t.x}-${t.y}`} className="bp-tag" style={at(4.9 + i * 1.3)}>
          <path d={`M${t.x} ${t.y - 13}L${t.x + 13} ${t.y}L${t.x} ${t.y + 13}L${t.x - 13} ${t.y}Z`} />
          <text x={t.x} y={t.y + 4}>{t.text}</text>
        </g>
      ))}
    </g>
  );
}

/** Short lights running along the grid, one per line. */
const PULSES = [
  { d: "M0 200H1440", delay: 0 }, { d: "M1440 640H0", delay: 3.5 }, { d: "M480 900V0", delay: 1.8 },
  { d: "M1200 0V900", delay: 5.2 }, { d: "M0 800H1440", delay: 7 },
];

/** The dashboard's background: a drawing board at night. Floor plans draft themselves and their walls are traced. */
export default function SiteScene() {
  return (
    <svg className="bp" viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
      <defs>
        <pattern id="bp-fine" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M40 0H0V40" /></pattern>
        <pattern id="bp-major" width="240" height="200" patternUnits="userSpaceOnUse"><path d="M240 0H0V200" /></pattern>
        <radialGradient id="bp-fade" cx="50%" cy="45%" r="70%">
          <stop offset="30%" stopColor="#fff" />
          <stop offset="100%" stopColor="#fff" stopOpacity=".25" />
        </radialGradient>
        <mask id="bp-mask"><rect width="1440" height="900" fill="url(#bp-fade)" /></mask>
      </defs>

      <g mask="url(#bp-mask)">
        <rect className="bp-grid" width="1440" height="900" fill="url(#bp-fine)" />
        <rect className="bp-grid" width="1440" height="900" fill="url(#bp-major)" />
        <Plan plan={PLAN_A} x={330} y={60} delay={0} />
        <Plan plan={PLAN_B} x={1010} y={420} delay={6} />
        {/* dimension lines, without figures */}
        <path className="bp-dim" d="M330 36H850M330 28V44M850 28V44M510 28V44M670 28V44" />
        <path className="bp-dim" d="M1394 420V840M1386 420H1402M1386 840H1402M1386 570H1402M1386 700H1402" />
        {PULSES.map((p) => <path key={p.d} className="bp-pulse" style={{ animationDelay: `${p.delay}s` }} pathLength={1} d={p.d} />)}
      </g>
    </svg>
  );
}
