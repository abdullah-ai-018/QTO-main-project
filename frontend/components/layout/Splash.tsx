/**
 * The loading screen when the app opens: the Contractors List mark draws its ring, the helmet rises into it, the ring
 * breaks into a soft pulse, and the name "CONTRACTORSLIST" with its line "AI-vetted construction O.S" is written out.
 * Pure CSS (theme.css + cl-theme.css), so it plays before any script has loaded. It plays once per browser session.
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
          <img className="splash-cl-mark" src="/assistant-logo-cl.png" alt="" />
          <img className="splash-cl-word" src="/contractorslist-tagline-light.png" alt="Contractors List" />
        </div>
      </div>
    </div>
  );
}
