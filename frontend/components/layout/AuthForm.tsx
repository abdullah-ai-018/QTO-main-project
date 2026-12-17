"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";
import type { User } from "@/lib/types";
import "./auth.css";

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
      await api<{ user: User }>(`/auth/${mode}`, { body }); // sets the HttpOnly session cookie
      window.location.href = "/";
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <main className="cl-auth">
      <div className="cl-auth-wrap">
        <div className="cl-auth-brand">
          <img src="/assistant-logo-cl.png" alt="Contractors List" />
          <div className="cl-auth-brand-text">
            <span>CONTRACTORS<b>LIST</b></span>
            <small>AI QUANTITY TAKEOFF</small>
          </div>
        </div>

        <form className="cl-auth-card" onSubmit={submit}>
          <div className="cl-auth-head">
            <h1>
              {mode === "login" ? "Log in"
                : mode === "forgot" ? "Forgot password"
                : mode === "reset" ? "Choose a new password"
                : "Create account"}
            </h1>
            <p>
              {mode === "login" ? "Sign in to upload drawings and manage your takeoffs."
                : mode === "forgot" ? "Enter your work email and we will generate a reset link."
                : mode === "reset" ? "Use at least 8 characters."
                : "One workspace per company. Invite project teammates anytime."}
            </p>
          </div>

          {mode === "register" && (
            <>
              <label className="field">
                Your name
                <input value={form.name} onChange={set("name")} autoComplete="name" placeholder="Jawad Abbas" />
              </label>
              <label className="field">
                Company
                <input required value={form.company} onChange={set("company")} autoComplete="organization" placeholder="Company name" />
              </label>
            </>
          )}

          {mode !== "reset" && (
            <label className="field">
              Work email
              <input type="email" required value={form.email} onChange={set("email")} autoComplete="email" placeholder="you@company.com" />
            </label>
          )}

          {mode !== "forgot" && (
            <label className="field">
              {mode === "reset" ? "New password" : "Password"}
              <input
                type="password"
                required
                minLength={mode === "register" || mode === "reset" ? 8 : 1}
                value={form.password}
                onChange={set("password")}
                autoComplete={mode === "login" ? "current-password" : "new-password"}
                placeholder="••••••••"
              />
              {mode === "register" && <span className="xs faint">At least 8 characters.</span>}
            </label>
          )}

          {mode === "reset" && (
            <label className="field">
              Confirm password
              <input type="password" required minLength={8} value={again} onChange={(e) => setAgain(e.target.value)} autoComplete="new-password" />
            </label>
          )}

          {mode === "login" && (
            <div className="cl-auth-row">
              <Link className="cl-auth-link" href="/forgot-password">Forgot password?</Link>
            </div>
          )}

          {error && <div className="error" role="alert">{error}</div>}
          {notice && <div className="notice" role="status">{notice}</div>}

          <button className="cl-auth-submit" disabled={busy}>
            {mode === "login" ? (busy ? "Logging in..." : "Log in")
              : mode === "forgot" ? (busy ? "Sending..." : "Send reset link")
              : mode === "reset" ? (busy ? "Saving..." : "Save password")
              : busy ? "Creating account..." : "Create account"}
          </button>

          <p className="cl-auth-foot">
            {mode === "login" ? <>New here? <Link className="cl-auth-link" href="/register">Create an account</Link></>
              : mode === "register" ? <>Already have an account? <Link className="cl-auth-link" href="/login">Log in</Link></>
              : <Link className="cl-auth-link" href="/login">Back to log in</Link>}
          </p>
        </form>
      </div>
    </main>
  );
}
