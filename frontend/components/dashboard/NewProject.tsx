"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, uploadWithProgress } from "@/lib/api";
import { useTradeCatalogue } from "@/lib/trades";
import { usePopup } from "@/lib/popup";
import type { Project } from "@/lib/types";
import DashIcon from "./Icons";
import ProcessList, { type GateSummary } from "./ProcessList";
import UploadPill, { type UploadState } from "./UploadPill";

interface Props {
  /** PDFs dropped on the dashboard before the form was opened: uploaded as soon as the project exists. */
  initialFiles?: File[];
  /** Existing project & already-uploaded PDFs restored after refreshing the Processing screen. */
  resumeProject?: Project | null;
  resumeFilenames?: string[];
  /** Closed without opening the project; `created` says a project was made, so the list must be read again. */
  onClose: (created: boolean) => void;
  onOpen: (project: Project, uploaded: boolean) => void;
}

const isPdf = (f: File) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf");

/** Two steps in one glass card: the project's details, then its plan PDFs. */
export default function NewProject({ initialFiles = [], resumeProject = null, resumeFilenames = [], onClose, onOpen }: Props) {
  const [project, setProject] = useState<Project | null>(resumeProject);
  const [form, setForm] = useState({ name: "", client: "", address: "", bid_due_date: "" });
  // Which trades this job is bid on. Drywall is ticked to start with because most jobs are, and a job must have at
  // least one trade; the rest is the estimator's choice and can still be changed on the project page later.
  const { trades: catalogue } = useTradeCatalogue();
  const [trades, setTrades] = useState<string[]>(["drywall"]);
  const toggle = (key: string) =>
    setTrades((on) => (on.includes(key) ? on.filter((k) => k !== key) : [...on, key]));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [queue, setQueue] = useState<File[]>([]);
  const [index, setIndex] = useState(0);
  const [state, setState] = useState<UploadState>(resumeFilenames.length ? "done" : "idle");
  const [sent, setSent] = useState(resumeFilenames.length ? 100 : 0);
  const [saved, setSaved] = useState(resumeFilenames.length > 0);
  const [uploaded, setUploaded] = useState<string[]>(resumeFilenames);
  const sending = useRef(false);
  const [settled, setSettled] = useState(false); // the processing has nothing left to wait for
  const [gateSummary, setGateSummary] = useState<GateSummary | null>(null);
  const [opening, setOpening] = useState(false);

  const locked = busy || state === "uploading"; // closing mid-way would lose sight of what is being saved
  const clearProcessingParam = useCallback(() => {
    try {
      const url = new URL(window.location.href);
      if (url.searchParams.has("processing")) {
        url.searchParams.delete("processing");
        window.history.replaceState(null, "", url.pathname + url.search);
      }
    } catch { /* ignore */ }
  }, []);
  const close = () => {
    if (!locked) {
      clearProcessingParam();
      onClose(!!project);
    }
  };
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

  const ready = uploaded.length > 0 && state !== "uploading" && settled && !(gateSummary?.hasFailures);
  const canOpenProject = uploaded.length > 0 && state !== "uploading" && Boolean(gateSummary?.sharedDone) && Boolean(gateSummary?.anyTradeReady || gateSummary?.allSettled);
  const heading = !project ? "New project" : ready ? "Your plan set is ready" : uploaded.length ? "Processing the plan set" : "Upload the plan set";

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const made = await api<Project>("/projects", { body: { ...form, bid_due_date: form.bid_due_date || null, trades } });
      setProject(made);
      try {
        const url = new URL(window.location.href);
        url.searchParams.set("processing", made.id);
        window.history.replaceState(null, "", url.pathname + url.search);
      } catch { /* ignore */ }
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
              <label>Client / GC<input value={form.client} onChange={set("client")} placeholder="e.g. Turner Construction" /></label>
              <label>Bid due<input type="date" value={form.bid_due_date} onChange={set("bid_due_date")} /></label>
              <label className="wide">Site address<input value={form.address} onChange={set("address")} placeholder="e.g. 616 Hartman Lane, Queens, NY" /></label>
            </div>
            {catalogue.length > 1 && (
              <fieldset className="dx-trades">
                <legend>Which trades are you bidding?</legend>
                <p className="dx-trades-why">Only these are offered inside the job, and only their work is processed. You can change this later.</p>
                <div className="dx-trade-row">
                  {catalogue.map((t) => {
                    const on = trades.includes(t.key);
                    const planned = t.status === "planned";
                    return (
                      <label key={t.key} className={`dx-trade${on ? " on" : ""}${planned ? " planned" : ""}`}>
                        <input type="checkbox" checked={on} onChange={() => toggle(t.key)} />
                        <span>{t.label}</span>
                        {planned && <small>not built yet</small>}
                      </label>
                    );
                  })}
                </div>
                {!trades.length && <p className="dx-trades-warn">Pick at least one, or the job opens as drywall.</p>}
              </fieldset>
            )}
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
              <div className="dx-files-grid" aria-label="Uploaded and organized">
                {uploaded.map((n, i) => (
                  <div className="dx-file-tile" key={`${n}-${i}`} title={n}>
                    <div className="dx-file-thumb">
                      <i /><i /><i />
                      <b>PDF</b>
                      <span className="dx-file-check" aria-hidden="true" />
                    </div>
                    <small>{n}</small>
                  </div>
                ))}
              </div>
            )}
            {error && <div className="dx-error" role="alert">{error}</div>}
            {/* a new upload starts the checklist again */}
            {uploaded.length > 0 && <ProcessList key={uploaded.length} projectId={project.id} onSettled={setSettled} onGateChange={setGateSummary} />}
            <footer>
              {state === "done" && (
                <button type="button" className="dx-btn quiet" onClick={() => { setState("idle"); setQueue([]); }}>Upload another</button>
              )}
              {!uploaded.length ? (
                <button type="button" className="dx-btn quiet" disabled={locked} onClick={() => { clearProcessingParam(); setOpening(true); onOpen(project, false); }}>
                  Skip, upload later <DashIcon name="arrow" size={14} />
                </button>
              ) : (
                <button type="button" data-open className="dx-btn" disabled={opening || !canOpenProject}
                  title={canOpenProject ? undefined : "Waiting for shared document processing and selected trade preparation"}
                  onClick={() => { clearProcessingParam(); setOpening(true); onOpen(project, true); }}>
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
