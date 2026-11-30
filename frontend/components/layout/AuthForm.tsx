"use client";

import Link from "next/link";
import { useState } from "react";
import PlanMotion from "@/components/layout/PlanMotion";
import ThemeToggle from "@/components/layout/ThemeToggle";
import { api } from "@/lib/api";
import type { User } from "@/lib/types";

type Mode = "login" | "register" | "forgot" | "reset";

export default function AuthForm({ mode }: { mode: Mode }) {
  const [form, setForm] = useState({ email: "", password: "", name: "", company: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [again, setAgain] = useState("");
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm({ ...form, [k]: e.target.value });

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setNotice("");
    if (mode === "forgot") {
      setBusy(true);
      try {
        const reply = await api<{ message: string }>("/auth/forgot-password", { body: { email: form.email } });
        setNotice(reply.message);
      } catch (err) {
        setError((err as Error).message);
      }
      setBusy(false);
      return;
    }
    if (mode === "reset") {
      if (form.password !== again) {
        setError("The two passwords are not the same.");
        return;
      }
      const token = new URLSearchParams(window.location.search).get("token") || "";
      setBusy(true);
      try {
        const reply = await api<{ message: string }>("/auth/reset-password", { body: { token, password: form.password } });
        setNotice(reply.message);
        setTimeout(() => { window.location.href = "/login"; }, 1800);
      } catch (err) {
        setError((err as Error).message);
        setBusy(false);
      }
      return;
    }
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
      <div className="auth-bg" aria-hidden="true" />
      <svg className="auth-lines" viewBox="0 0 1200 700" preserveAspectRatio="none" aria-hidden="true">
        <path d="M0 520 L420 520 L420 330 L860 330 L860 140 L1200 140" />
        <path d="M0 610 L640 610 L640 430 L1200 430" style={{ animationDuration: "19s" }} />
        <path className="au-solid" pathLength={1} d="M120 650 L560 650" />
        <path className="au-solid" pathLength={1} d="M860 90 L1160 90" style={{ animationDelay: "3s" }} />
      </svg>
      <div className="auth-chip" style={{ top: "18%", right: "40%" }} aria-hidden="true"><b>✓</b> Walls found</div>
      <div className="auth-chip" style={{ bottom: "14%", right: "38%", animationDelay: "-3s" }} aria-hidden="true"><b>✓</b> Board counted</div>
      <ThemeToggle className="auth-theme" />
      <div className="auth-brand"><img src="/protake-mark.png" alt="" height={28} /><img src="/protake-word.png" alt="Protake" height={8} /></div>
      <section className="auth-art">
        <div className="lede">
          <h2>From plan set to <em>board count</em> before lunch.</h2>
          <p>Upload the PDFs, let it find walls, rooms and doors, check what it found, and export the material list.</p>
        </div>
        <div className="auth-device" aria-hidden="true">
          <div className="bar"><i /><i /><i /></div>
          <PlanMotion />
        </div>
      </section>
      <section className="auth-form">
        <form onSubmit={submit}>
          <div>
            <h1>{mode === "login" ? "Log in" : mode === "forgot" ? "Forgot your password?" : mode === "reset" ? "Choose a new password" : "Create your account"}</h1>
            <p className="muted small" style={{ marginTop: 6 }}>
              {mode === "login" ? "Pick up where you left off."
                : mode === "forgot" ? "Type your email. We send you a link to choose a new password."
                : mode === "reset" ? "Use at least 8 characters."
                : "One account per company. Add the people of a project when you create it."}
            </p>
          </div>
          {mode === "register" && (
            <>
              <label className="field">Your name<input value={form.name} onChange={set("name")} autoComplete="name" /></label>
              <label className="field">Company<input required value={form.company} onChange={set("company")} autoComplete="organization" /></label>
            </>
          )}
          {mode !== "reset" && (
            <label className="field">Work email<input type="email" required value={form.email} onChange={set("email")} autoComplete="email" /></label>
          )}
          {mode !== "forgot" && (
            <label className="field">
              {mode === "reset" ? "New password" : "Password"}
              <input type="password" required minLength={mode === "register" || mode === "reset" ? 8 : 1} value={form.password}
                onChange={set("password")} autoComplete={mode === "login" ? "current-password" : "new-password"} />
              {mode === "register" && <span className="xs faint">At least 8 characters.</span>}
            </label>
          )}
          {mode === "reset" && (
            <label className="field">Type it again
              <input type="password" required minLength={8} value={again} onChange={(e) => setAgain(e.target.value)} autoComplete="new-password" />
            </label>
          )}
          {mode === "login" && <p className="small" style={{ margin: 0 }}><Link href="/forgot-password">Forgot password?</Link></p>}
          {error && <div className="error" role="alert">{error}</div>}
          {notice && <div className="notice" role="status">{notice}</div>}
          <button className="primary" disabled={busy}>
            {mode === "login" ? (busy ? "Logging in..." : "Log in")
              : mode === "forgot" ? (busy ? "Sending..." : "Send me the link")
              : mode === "reset" ? (busy ? "Saving..." : "Save new password")
              : busy ? "Creating account..." : "Create account"}
          </button>
          <p className="small muted" style={{ margin: 0 }}>
            {mode === "login" ? <>New here? <Link href="/register">Create an account</Link></>
              : mode === "register" ? <>Already have an account? <Link href="/login">Log in</Link></>
              : <><Link href="/login">Back to log in</Link></>}
          </p>
        </form>
      </section>
    </div>
  );
}
