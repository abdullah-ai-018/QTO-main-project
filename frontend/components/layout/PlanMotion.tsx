/**
 * The login page's picture: a floor plan that draws itself wall by wall, its doors swing open, the rooms are named,
 * a wall run is measured and a light sweeps across it. All CSS; it holds still for people who ask for less motion.
 */
export default function PlanMotion() {
  const W = "#9fbbd4";
  const draw = (delay: number) => ({ ["--d" as string]: `${delay}s` }) as React.CSSProperties;
  return (
    <svg className="plan pm" viewBox="96 100 628 490" preserveAspectRatio="xMidYMid meet" aria-hidden>
      <defs>
        <linearGradient id="pm-sweep" x1="0" x2="1">
          <stop offset="0" stopColor="#f2c230" stopOpacity="0" />
          <stop offset=".5" stopColor="#f2c230" stopOpacity=".28" />
          <stop offset="1" stopColor="#f2c230" stopOpacity="0" />
        </linearGradient>
        <clipPath id="pm-clip"><path d="M120 120H700V520H120Z" /></clipPath>
      </defs>
      <g className="pm-grid" stroke="#fff" strokeOpacity=".06" strokeWidth="1">
        {Array.from({ length: 13 }, (_, i) => <path key={`v${i}`} d={`M${96 + i * 52} 100V590`} />)}
        {Array.from({ length: 10 }, (_, i) => <path key={`h${i}`} d={`M96 ${100 + i * 52}H724`} />)}
      </g>
      <g fill="none" stroke={W} strokeWidth="7" strokeLinejoin="miter">
        <path className="pm-draw" pathLength={1} style={draw(0)} d="M120 120H700V520H120Z" />
        <path className="pm-draw" pathLength={1} style={draw(1.2)} d="M120 300H330M380 300H460M510 300H700" />
        <path className="pm-draw" pathLength={1} style={draw(1.7)} d="M120 360H230M280 360H520M570 360H700" />
        <path className="pm-draw" pathLength={1} style={draw(2.2)} d="M330 120V300M520 120V300M300 360V520M500 360V520" />
      </g>
      <g fill="none" stroke={W} strokeWidth="1.5">
        {[["M330 300A50 50 0 0 0 380 250M380 300V250", 380, 300], ["M460 300A50 50 0 0 0 510 250M510 300V250", 510, 300],
          ["M230 360A50 50 0 0 1 280 410M280 360V410", 280, 360], ["M520 360A50 50 0 0 1 570 410M570 360V410", 570, 360]].map(([d, x, y], i) => (
          <path key={i} d={d as string} className="pm-door" style={{ ...draw(3 + i * 0.25), transformOrigin: `${x}px ${y}px` }} />
        ))}
      </g>
      <g fill="#c9dbea" fontSize="13" fontFamily="inherit">
        {[["Office 101", 190, 215], ["Conf 102", 390, 215], ["Office 103", 575, 215], ["Corridor", 370, 335], ["Office 111", 170, 450], ["Office 112", 375, 450], ["Storage", 565, 450]].map(([t, x, y], i) => (
          <text key={t as string} x={x as number} y={y as number} className="pm-label" style={draw(3.4 + i * 0.18)}>{t}</text>
        ))}
      </g>
      <path className="pm-draw pm-run" pathLength={1} style={draw(4.6)} d="M120 520H700" stroke="#f2c230" strokeWidth="7" fill="none" />
      <g className="pm-dim" style={draw(5.6)} stroke="#f2c230" strokeWidth="1.5">
        <path d="M120 560H700M120 548v24M700 548v24" />
      </g>
      <g className="pm-dim" style={draw(5.9)}>
        <rect x="352" y="546" width="96" height="28" rx="3" fill="#f2c230" />
        <text x="400" y="565" textAnchor="middle" fill="#17222c" fontSize="14" fontWeight="650" fontFamily="inherit">58&apos;-0&quot; LF</text>
      </g>
      <g className="pm-dim" style={draw(5.6)}>
        <circle cx="120" cy="520" r="7" fill="#fff" stroke="#f2c230" strokeWidth="2.5" />
        <circle cx="700" cy="520" r="7" fill="#fff" stroke="#f2c230" strokeWidth="2.5" />
      </g>
      <g clipPath="url(#pm-clip)"><rect className="pm-sweep" x="120" y="120" width="140" height="400" fill="url(#pm-sweep)" /></g>
    </svg>
  );
}
