"use client";

import { useEffect, useState } from "react";

/** Only visible while the optional temporary testing gate is enabled. */
export default function TestSignOut() {
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/test-access", { cache: "no-store", signal: controller.signal })
      .then((response) => response.json()).then((result) => setEnabled(result.enabled === true)).catch(() => {});
    return () => controller.abort();
  }, []);
  if (!enabled) return null;
  async function signOut() {
    setBusy(true); setError(false);
    try {
      const response = await fetch("/api/test-access", { method: "DELETE" });
      if (!response.ok) throw new Error("Sign out failed");
      window.location.assign("/login");
    } catch { setBusy(false); setError(true); }
  }
  return <button type="button" onClick={signOut} disabled={busy} aria-label={error ? "Sign out failed. Retry sign out" : "Sign out"}
    title={error ? "Sign out failed. Please try again." : "Sign out"}
    style={{ display: "grid", placeItems: "center", flex: "none", width: 32, height: 32, padding: 6,
      border: "1px solid #6668", borderRadius: 8, background: "transparent", color: "inherit", cursor: "pointer" }}>
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
      <path d="M10 4H5v16h5m5-12 4 4-4 4m4-4H9" />
    </svg>
  </button>;
}
