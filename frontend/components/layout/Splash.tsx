/**
 * The loading screen when the app opens. A ring draws itself in the middle of the screen, the Protake mark rises into
 * it out of a blur, the ring breaks into a soft pulse, the mark steps aside and the name is written out beside it, a
 * light sweeps across, and the screen lifts away. Light theme: blue screen, white logo. Dark theme: black screen,
 * dark-yellow logo.
 *
 * Pure CSS (theme.css), so it plays before any script has loaded and never blocks the app. It plays once per browser
 * session: the head script marks the session, and later page loads skip it.
 */
export default function Splash() {
  return (
    <div className="splash" aria-hidden="true">
      <div className="splash-glow" />
      <div className="splash-stage">
        <svg className="splash-ring" viewBox="0 0 120 120">
          <circle cx="60" cy="60" r="54" pathLength={1} />
        </svg>
        <span className="splash-pulse" />
        <div className="splash-logo">
          <span className="splash-mark" />
          <span className="splash-word" />
        </div>
      </div>
      <p className="splash-line">Drywall takeoff</p>
    </div>
  );
}
