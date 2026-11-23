"use client";

import Link from "next/link";
import { useState } from "react";
import { Logo } from "@/components/layout/AppShell";
import PlanMotion from "@/components/layout/PlanMotion";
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
      <section className="auth-art">
        <div className="brand"><Logo size={28} /> Drywall Takeoff</div>
        <PlanMotion />
        <div className="lede">
          <h2>From plan set to board count before lunch.</h2>
          <p>Upload the PDFs, let it find walls, rooms and doors, check what it found, and export the material list.</p>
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
