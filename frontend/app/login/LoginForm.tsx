"use client";

import { useState } from "react";
import Brand from "@/components/layout/Brand";

export default function LoginForm({ username: seedUsername, password: seedPassword, configured, destination }: {
  username: string; password: string; configured: boolean; destination: string;
}) {
  const [username, setUsername] = useState(seedUsername);
  const [password, setPassword] = useState(seedPassword);
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function signIn(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setError("");
    try {
      const response = await fetch("/api/test-access", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }) });
      if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        throw new Error(result.detail || "Could not sign in. Please try again.");
      }
      window.location.assign(destination);
    } catch (failure) {
      setError(failure instanceof TypeError ? "Cannot connect. Check your connection and try again."
        : failure instanceof Error ? failure.message : "Could not sign in. Please try again.");
      setBusy(false);
    }
  }

  return (
    <main className="qto-login">
      <div className="qto-login-photo" aria-hidden="true" />
      <div className="qto-login-shade" aria-hidden="true" />
      <header className="qto-login-header"><Brand href="/login" /><span className="qto-login-product">Your takeoff workspace</span></header>
      <div className="qto-login-content">
        <section className="qto-login-story" aria-label="Construction takeoff workspace">
          <span className="qto-login-eyebrow"><i /> BUILT FOR THE WAY YOU BUILD</span>
          <h1>Every great build<br />starts with a plan.</h1>
          <p>Your drawings, takeoffs and quantities.<br />One place to bring it all together.</p>
          <div className="qto-login-rule" />
          <span className="qto-login-story-note">FROM THE FIRST DRAWING TO THE FINAL QUANTITY.</span>
        </section>
        <section className="qto-login-card" aria-labelledby="sign-in-title">
          <div className="qto-login-card-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5"><path d="M5 20V4h10v16M3 20h18M9 8h2m-2 4h2m-2 4h2m4-5h4v9" /></svg></div>
          <h2 id="sign-in-title">Welcome back</h2>
          <p className="qto-login-intro">Sign in to your project workspace.</p>
          <form onSubmit={signIn}>
            <label htmlFor="login-username">Username</label>
            <input id="login-username" name="username" autoComplete="username" value={username}
              onChange={(event) => setUsername(event.target.value)} required disabled={busy} spellCheck={false} autoCapitalize="none" />
            <label htmlFor="login-password">Password</label>
            <div className="qto-login-password">
              <input id="login-password" name="password" type={visible ? "text" : "password"} autoComplete="current-password"
                value={password} onChange={(event) => setPassword(event.target.value)} required disabled={busy} />
              <button type="button" aria-label={visible ? "Hide password" : "Show password"} aria-pressed={visible}
                onClick={() => setVisible(!visible)} disabled={busy}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z" /><circle cx="12" cy="12" r="3" />{visible && <path d="m3 3 18 18" />}</svg>
              </button>
            </div>
            {!configured && <p className="qto-login-error" role="alert">Sign-in is not configured yet. Please contact your administrator.</p>}
            {error && <p className="qto-login-error" role="alert">{error}</p>}
            <button type="submit" className="qto-login-submit" disabled={busy || !configured}>
              {busy ? "Signing in…" : "Sign in"}<span aria-hidden="true">→</span>
            </button>
          </form>
          <div className="qto-login-card-footer"><span aria-hidden="true">◇</span> Drawings. Takeoffs. Built together.</div>
        </section>
      </div>
      <footer className="qto-login-footer"><span>© {new Date().getFullYear()} Contractorlist Pro</span><span>Plan with clarity. Build with confidence.</span></footer>
    </main>
  );
}
