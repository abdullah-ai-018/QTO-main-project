"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, uploadWithProgress } from "@/lib/api";
import { usePopup } from "@/lib/popup";
import type { Project } from "@/lib/types";
import DashIcon from "./Icons";
import ProcessList from "./ProcessList";
import UploadPill, { type UploadState } from "./UploadPill";

interface Props {
  /** PDFs dropped on the dashboard before the form was opened: uploaded as soon as the project exists. */
  initialFiles?: File[];
  /** Closed without opening the project; `created` says a project was made, so the list must be read again. */
  onClose: (created: boolean) => void;
  onOpen: (project: Project, uploaded: boolean) => void;
}

const isPdf = (f: File) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf");

/** Two steps in one glass card: the project's details (and people), then its plan PDFs. */
export default function NewProject({ initialFiles = [], onClose, onOpen }: Props) {
  const [project, setProject] = useState<Project | null>(null);
  const [form, setForm] = useState({ name: "", client: "", address: "", bid_due_date: "" });
  const [team, setTeam] = useState<{ email: string; password: string }[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [queue, setQueue] = useState<File[]>([]);
  const [index, setIndex] = useState(0);
  const [state, setState] = useState<UploadState>("idle");
  const [sent, setSent] = useState(0);
  const [saved, setSaved] = useState(false);
  const [uploaded, setUploaded] = useState<string[]>([]);
  const sending = useRef(false);
  const [settled, setSettled] = useState(false); // the processing has nothing left to wait for
  const [opening, setOpening] = useState(false);

  const locked = busy || state === "uploading"; // closing mid-way would lose sight of what is being saved
  const close = () => { if (!locked) onClose(!!project); };
  const box = usePopup<HTMLDivElement>(close);
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value });

  const send = useCallback(async (target: Project, file: File) => {
    if (sending.current) return;
    sending.current = true;
    setError("");
    setSent(0);
    setSaved(false);
    setSettled(false);
    setState("uploading");
    const data = new FormData();
    data.append("file", file);
    try {
      await uploadWithProgress(`/projects/${target.id}/files`, data, setSent);
      setSaved(true);
    } catch (e) {
      setError(`${file.name}: ${(e as Error).message}`);
      setState("idle");
      setQueue([]);
    } finally {
      sending.current = false;
    }
  }, []);

  const addFiles = useCallback((files: File[], target: Project) => {
    const pdfs = files.filter(isPdf);
    if (!pdfs.length) { setError("Only PDF files can be uploaded."); return; }
    setQueue(pdfs);
    setIndex(0);
    void send(target, pdfs[0]);
  }, [send]);

  // One file after another: each waits for its tick before the next starts.
  const finished = () => {
    if (!project) return;
    setUploaded((names) => [...names, queue[index].name]);
    if (index + 1 < queue.length) {
      setIndex(index + 1);
      void send(project, queue[index + 1]);
    } else setState("done");
  };

  useEffect(() => { if (state === "done" && settled) box.current?.querySelector<HTMLButtonElement>("[data-open]")?.focus(); }, [state, settled, box]);

  const ready = uploaded.length > 0 && state !== "uploading" && settled;
  const heading = !project ? "New project" : ready ? "Your plan set is ready" : uploaded.length ? "Processing the plan set" : "Upload the plan set";

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const members = team.filter((m) => m.email.trim() || m.password);
      const made = await api<Project>("/projects", { body: { ...form, bid_due_date: form.bid_due_date || null, members } });
      setProject(made);
      if (initialFiles.length) addFiles(initialFiles, made);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="dx-modal" role="dialog" aria-modal="true" aria-label="New project" onClick={() => { if (!project) close(); }}>
      <div ref={box} className="dx-sheet dx-glass" tabIndex={-1} onClick={(e) => e.stopPropagation()}>
        <header>
          <div>
            <h2>{heading}</h2>
            <p className="dx-step">{project ? `Step 2 of 2 · ${project.name}` : "Step 1 of 2 · project details"}</p>
          </div>
          <button type="button" className="dx-x" onClick={close} disabled={locked} aria-label="Close">×</button>
        </header>

        {!project ? (
          <form onSubmit={create}>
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
            {initialFiles.length > 0 && <p className="dx-ready">Ready to upload: {initialFiles.map((f) => f.name).join(", ")}</p>}
            {error && <div className="dx-error" role="alert">{error}</div>}
            <footer>
              <button type="button" className="dx-btn quiet" onClick={close}>Cancel</button>
              <button className="dx-btn" disabled={busy}>{busy ? "Creating…" : "Continue to upload"} <DashIcon name="arrow" size={14} /></button>
            </footer>
          </form>
        ) : (
          <>
            <UploadPill state={state} sent={sent} saved={saved} filename={queue[index]?.name || ""}
              onFiles={(files) => addFiles(files, project)} onDone={finished} />
            {state !== "done" && <p className="dx-vector">Vector PDFs only</p>}
            {queue.length > 1 && state !== "done" && <p className="dx-ready">File {index + 1} of {queue.length}</p>}
            {uploaded.length > 0 && (
              <ul className="dx-uploaded">{uploaded.map((n, i) => <li key={`${n}-${i}`}>✓ {n}</li>)}</ul>
            )}
            {error && <div className="dx-error" role="alert">{error}</div>}
            {/* a new upload starts the checklist again */}
            {uploaded.length > 0 && <ProcessList key={uploaded.length} projectId={project.id} onSettled={setSettled} />}
            <footer>
              {state === "done" && (
                <button type="button" className="dx-btn quiet" onClick={() => { setState("idle"); setQueue([]); }}>Upload another</button>
              )}
              {!uploaded.length ? (
                <button type="button" className="dx-btn quiet" disabled={locked} onClick={() => { setOpening(true); onOpen(project, false); }}>
                  Skip, upload later <DashIcon name="arrow" size={14} />
                </button>
              ) : (
                <button type="button" data-open className="dx-btn" disabled={opening}
                  title={ready ? undefined : "The processing carries on while you are inside the project"}
                  onClick={() => { setOpening(true); onOpen(project, true); }}>
                  {opening ? "Opening…" : "Open project"} <DashIcon name="arrow" size={14} />
                </button>
              )}
            </footer>
          </>
        )}
      </div>
    </div>
  );
}
