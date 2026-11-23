"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";

interface Member {
  id: string;
  email: string;
  name: string;
}

const MAX = 3;

/** The people added to this project. Each one logs in with the email and password chosen here and sees only this project. */
export default function TeamPanel({ projectId }: { projectId: string }) {
  const [members, setMembers] = useState<Member[] | null>(null);
  const [form, setForm] = useState({ email: "", password: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<Member[]>(`/projects/${projectId}/members`).then(setMembers).catch((e) => setError(e.message));
  }, [projectId]);

  async function add(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const made = await api<Member>(`/projects/${projectId}/members`, { body: form });
      setMembers((m) => [...(m || []), made]);
      setForm({ email: "", password: "" });
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function remove(m: Member) {
    if (!confirm(`Remove ${m.email}? They can no longer log in.`)) return;
    try {
      await api(`/projects/${projectId}/members/${m.id}`, { method: "DELETE" });
      setMembers((xs) => (xs || []).filter((x) => x.id !== m.id));
    } catch (err) {
      setError((err as Error).message);
    }
  }

  const full = (members?.length || 0) >= MAX;
  return (
    <section className="panel" aria-label="People on this project">
      <div className="panel-head"><h2 style={{ margin: 0 }}>People on this project</h2><span className="spacer" /><span className="small muted">{members?.length ?? 0} of {MAX}</span></div>
      <div className="panel-body stack" style={{ gap: 14 }}>
        <p className="small muted" style={{ margin: 0 }}>
          Choose an email and a password for each person and share them. They log in with these, land in this project, and see the same walls you trace, as you work.
        </p>
        {error && <div className="error" role="alert">{error}</div>}
        {members === null ? <p className="muted">Loading…</p> : members.length === 0 ? <p className="muted small">Nobody added yet.</p> : (
          <ul className="team-list">
            {members.map((m) => (
              <li key={m.id}><span className="avatar-dot" aria-hidden="true">{m.email[0].toUpperCase()}</span><span style={{ flex: 1 }}>{m.email}</span>
                <button className="ghost small" onClick={() => void remove(m)}>Remove</button></li>
            ))}
          </ul>
        )}
        {!full && (
          <form onSubmit={add} className="team-row">
            <label className="field">Email<input type="email" required value={form.email} autoComplete="off" onChange={(e) => setForm({ ...form, email: e.target.value })} /></label>
            <label className="field">Password<input type="text" required minLength={8} value={form.password} autoComplete="off" placeholder="at least 8 characters"
              onChange={(e) => setForm({ ...form, password: e.target.value })} /></label>
            <button className="primary" disabled={busy}>{busy ? "Adding…" : "Add person"}</button>
          </form>
        )}
      </div>
    </section>
  );
}
