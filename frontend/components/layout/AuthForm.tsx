"use client";

import Link from "next/link";
import { useState } from "react";
import { Logo } from "@/components/layout/AppShell";
import { api } from "@/lib/api";
import type { User } from "@/lib/types";

/** A floor plan in cyanotype: walls, door swings and one wall run being measured. */
function PlanArt() {
  const W = "#9fbbd4";
  return (
    <svg className="plan" viewBox="96 100 628 490" preserveAspectRatio="xMidYMid meet" aria-hidden>
      <g fill="none" stroke={W} strokeWidth="7" strokeLinejoin="miter">
        <path d="M120 120H700V520H120Z" />
        <path d="M120 300H330M380 300H460M510 300H700" />
        <path d="M120 360H230M280 360H520M570 360H700" />
        <path d="M330 120V300M520 120V300M300 360V520M500 360V520" />
      </g>
      <g fill="none" stroke={W} strokeWidth="1.5" opacity=".8">
        <path d="M330 300A50 50 0 0 0 380 250M380 300V250" />
        <path d="M460 300A50 50 0 0 0 510 250M510 300V250" />
        <path d="M230 360A50 50 0 0 1 280 410M280 360V410" />
        <path d="M520 360A50 50 0 0 1 570 410M570 360V410" />
      </g>
      <g fill="#c9dbea" fontSize="13" fontFamily="inherit" opacity=".9">
        <text x="190" y="215">Office 101</text>
        <text x="390" y="215">Conf 102</text>
        <text x="575" y="215">Office 103</text>
        <text x="370" y="335">Corridor</text>
        <text x="170" y="450">Office 111</text>
        <text x="375" y="450">Office 112</text>
        <text x="565" y="450">Storage</text>
      </g>
      {/* the wall run being taken off */}
      <path d="M120 520H700" stroke="#f2c230" strokeWidth="7" />
      <g stroke="#f2c230" strokeWidth="1.5">
        <path d="M120 560H700M120 548v24M700 548v24" />
      </g>
      <rect x="352" y="546" width="96" height="28" rx="3" fill="#f2c230" />
      <text x="400" y="565" textAnchor="middle" fill="#17222c" fontSize="14" fontWeight="650" fontFamily="inherit">58&apos;-0&quot; LF</text>
      <circle cx="120" cy="520" r="7" fill="#fff" stroke="#f2c230" strokeWidth="2.5" />
      <circle cx="700" cy="520" r="7" fill="#fff" stroke="#f2c230" strokeWidth="2.5" />
    </svg>
  );
}

export default function AuthForm({ mode }: { mode: "login" | "register" }) {
  const [form, setForm] = useState({ email: "", password: "", name: "", company: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm({ ...form, [k]: e.target.value });

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const body = mode === "login" ? { email: form.email, password: form.password } : form;
      await api<{ user: User }>(`/auth/${mode}`, { body });  // sets the HttpOnly session cookie
      window.location.href = "/projects";
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <div className="auth">
      <section className="auth-art">
        <div className="brand"><Logo size={28} /> Drywall Takeoff</div>
        <PlanArt />
        <div className="lede">
          <h2>From plan set to board count before lunch.</h2>
          <p>Upload the PDFs, let it find walls, rooms and doors, check what it found, and export the material list.</p>
        </div>
      </section>
      <section className="auth-form">
        <form onSubmit={submit}>
          <div>
            <h1>{mode === "login" ? "Log in" : "Create your account"}</h1>
            <p className="muted small" style={{ marginTop: 6 }}>
              {mode === "login" ? "Pick up where you left off." : "One account per company. Invite your estimators later."}
            </p>
          </div>
          {mode === "register" && (
            <>
              <label className="field">Your name<input value={form.name} onChange={set("name")} autoComplete="name" /></label>
              <label className="field">Company<input required value={form.company} onChange={set("company")} autoComplete="organization" /></label>
            </>
          )}
          <label className="field">Work email<input type="email" required value={form.email} onChange={set("email")} autoComplete="email" /></label>
          <label className="field">
            Password
            <input type="password" required minLength={mode === "register" ? 8 : 1} value={form.password}
              onChange={set("password")} autoComplete={mode === "login" ? "current-password" : "new-password"} />
            {mode === "register" && <span className="xs faint">At least 8 characters.</span>}
          </label>
          {error && <div className="error" role="alert">{error}</div>}
          <button className="primary" disabled={busy}>
            {busy ? (mode === "login" ? "Logging in..." : "Creating account...") : mode === "login" ? "Log in" : "Create account"}
          </button>
          <p className="small muted" style={{ margin: 0 }}>
            {mode === "login" ? <>New here? <Link href="/register">Create an account</Link></> : <>Already have an account? <Link href="/login">Log in</Link></>}
          </p>
        </form>
      </section>
    </div>
  );
}
