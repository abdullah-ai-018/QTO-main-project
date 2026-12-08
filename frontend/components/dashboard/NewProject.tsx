"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { usePopup } from "@/lib/popup";
import type { Project } from "@/lib/types";
import DashIcon from "./Icons";

/** The new-project form, with the people to add to it, in a glass sheet over the dashboard. */
export default function NewProject({ onClose, onCreated }: { onClose: () => void; onCreated: (project: Project) => void }) {
  const box = usePopup<HTMLFormElement>(onClose);
  const [form, setForm] = useState({ name: "", client: "", address: "", bid_due_date: "" });
  const [team, setTeam] = useState<{ email: string; password: string }[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value });

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const members = team.filter((m) => m.email.trim() || m.password);
      onCreated(await api<Project>("/projects", { body: { ...form, bid_due_date: form.bid_due_date || null, members } }));
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <div className="dx-modal" role="dialog" aria-modal="true" aria-label="New project" onClick={onClose}>
      <form ref={box} className="dx-sheet dx-glass" tabIndex={-1} onSubmit={create} onClick={(e) => e.stopPropagation()}>
        <header><h2>New project</h2><button type="button" className="dx-x" onClick={onClose} aria-label="Close">×</button></header>
        <div className="dx-fields">
          <label className="wide">Project name<input required autoFocus value={form.name} onChange={set("name")} placeholder="e.g. 120 Main St, 3rd floor fit-out" /></label>
          <label>Client / GC<input value={form.client} onChange={set("client")} /></label>
          <label>Bid due<input type="date" value={form.bid_due_date} onChange={set("bid_due_date")} /></label>
          <label className="wide">Site address<input value={form.address} onChange={set("address")} /></label>
        </div>
        <div className="dx-team">
          <b>People on this project</b>
          <p>Optional, up to 3. Choose an email and a password for each person and share them. They log in with these and see only this project.</p>
          {team.map((m, i) => (
            <div key={i} className="dx-person">
              <input type="email" value={m.email} autoComplete="off" placeholder="Email" aria-label="Email"
                onChange={(e) => setTeam(team.map((x, j) => (j === i ? { ...x, email: e.target.value } : x)))} />
              <input type="text" minLength={8} value={m.password} autoComplete="off" placeholder="Password, at least 8 characters" aria-label="Password"
                onChange={(e) => setTeam(team.map((x, j) => (j === i ? { ...x, password: e.target.value } : x)))} />
              <button type="button" className="dx-x" onClick={() => setTeam(team.filter((_, j) => j !== i))} aria-label="Remove this person">×</button>
            </div>
          ))}
          {team.length < 3 && (
            <button type="button" className="dx-btn quiet" onClick={() => setTeam([...team, { email: "", password: "" }])}>
              <DashIcon name="plus" size={14} /> Add a person
            </button>
          )}
        </div>
        {error && <div className="dx-error" role="alert">{error}</div>}
        <footer>
          <button type="button" className="dx-btn quiet" onClick={onClose}>Cancel</button>
          <button className="dx-btn" disabled={busy}>{busy ? "Creating…" : "Create project"}</button>
        </footer>
      </form>
    </div>
  );
}
