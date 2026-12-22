"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, uploadWithProgress } from "@/lib/api";
import { usePopup } from "@/lib/popup";
import type { Project, Trade } from "@/lib/types";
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
const stemName = (f?: File) => (f ? f.name.replace(/\.pdf$/i, "").replace(/[_-]+/g, " ").trim() : "");
const formatMb = (bytes: number) => `${Math.max(0.1, bytes / (1024 * 1024)).toFixed(1)} MB`;

/**
 * PDF Upload -> Trade Selection -> Project Creation / Trade Assignment -> Processing -> Shared Takeoff Studio.
 * No project or Celery job starts until the PDFs are staged and the trade (Drywall or Roofing) is confirmed.
 */
export default function NewProject({ initialFiles = [], onClose, onOpen }: Props) {
  const initialPdfs = initialFiles.filter(isPdf);
  const [staged, setStaged] = useState<File[]>(initialPdfs);
  const [step, setStep] = useState<"upload" | "trade">(initialPdfs.length > 0 ? "trade" : "upload");
  const [project, setProject] = useState<Project | null>(null);
  const [form, setForm] = useState<{ name: string; client: string; address: string; bid_due_date: string; trade: Trade }>({
    name: stemName(initialPdfs[0]), client: "", address: "", bid_due_date: "", trade: "drywall",
  });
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

  const stageFiles = useCallback((files: File[]) => {
    const pdfs = files.filter(isPdf);
    if (!pdfs.length) { setError("Only PDF files can be uploaded."); return; }
    setError("");
    setStaged((prev) => {
      const next = [...prev];
      for (const f of pdfs) {
        if (!next.some((x) => x.name === f.name && x.size === f.size)) next.push(f);
      }
      return next;
    });
    setForm((prev) => (prev.name.trim() ? prev : { ...prev, name: stemName(pdfs[0]) }));
    setStep("trade");
  }, []);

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
    const endpoint = target.trade === "roofing"
      ? `/roofing/projects/${target.id}/documents`
      : `/projects/${target.id}/files`;
    try {
      await uploadWithProgress(endpoint, data, setSent);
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
  const currentStep = project ? 3 : step === "trade" ? 2 : 1;
  const heading = project
    ? (ready ? "Your plan set is ready" : uploaded.length ? "Processing drawings" : "Upload drawings")
    : (step === "upload" ? "Upload drawings" : "Configure & start takeoff");
  const subtitle = project
    ? `${project.name} · ${project.trade === "roofing" ? "Roofing QTO" : "Drywall QTO"}`
    : (step === "upload" ? "Drop or choose your construction PDF set first" : "Select the trade pipeline before processing starts");

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const made = await api<Project>("/projects", { body: { ...form, bid_due_date: form.bid_due_date || null } });
      setProject(made);
      if (staged.length) addFiles(staged, made);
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
            <p className="dx-step">{subtitle}</p>
          </div>
          <button type="button" className="dx-x" onClick={close} disabled={locked} aria-label="Close">×</button>
        </header>

        <div className="dx-stepper" aria-label="Progress">
          <div className={`dx-step-item ${currentStep > 1 ? "done" : currentStep === 1 ? "active" : ""}`}>
            <i>{currentStep > 1 ? "✓" : "1"}</i><span>Upload PDF</span>
          </div>
          <div className={`dx-step-item ${currentStep > 2 ? "done" : currentStep === 2 ? "active" : ""}`}>
            <i>{currentStep > 2 ? "✓" : "2"}</i><span>Select Trade</span>
          </div>
          <div className={`dx-step-item ${ready ? "done" : currentStep === 3 ? "active" : ""}`}>
            <i>{ready ? "✓" : "3"}</i><span>Process &amp; Studio</span>
          </div>
        </div>

        {!project && step === "upload" ? (
          <div>
            <UploadPill state="idle" sent={0} saved={false} filename="" onFiles={stageFiles} onDone={() => undefined} />
            <p className="dx-vector">Stage PDF drawings first, then assign Drywall or Roofing before processing begins.</p>
            {error && <div className="dx-error" role="alert">{error}</div>}
            <footer className="dx-foot-split">
              <button type="button" className="dx-btn quiet" onClick={close}>Cancel</button>
              <button type="button" className="dx-btn quiet" onClick={() => { setError(""); setStep("trade"); }}>
                Skip upload for now <DashIcon name="arrow" size={14} />
              </button>
            </footer>
          </div>
        ) : !project ? (
          <form onSubmit={create}>
            <div className="dx-fields">
              <div className="wide">
                <label>
                  Trade
                  <select aria-label="Project trade" value={form.trade}
                    onChange={(e) => setForm({ ...form, trade: e.target.value as Trade })}>
                    <option value="drywall">Drywall QTO — Floor plans, partitions &amp; wall types</option>
                    <option value="roofing">Roofing QTO — Roof plans, framing, demo, assemblies &amp; specs</option>
                  </select>
                </label>
                <p className="dx-trade-hint">
                  {form.trade === "roofing"
                    ? "Runs Roofing 11-category classification, OCR, assemblies, slope & Squares inside the Takeoff Studio."
                    : "Runs Drywall wall-tag detection, room areas, heights, board & framing takeoff inside the Takeoff Studio."}
                </p>
              </div>
              <label className="wide">Project name<input required autoFocus value={form.name} onChange={set("name")} placeholder={form.trade === "roofing" ? "e.g. North Warehouse Re-Roof" : "e.g. 120 Main St, 3rd floor fit-out"} /></label>
              <label>Client / GC<input value={form.client} onChange={set("client")} placeholder="e.g. Turner Construction" /></label>
              <label>Bid due<input type="date" value={form.bid_due_date} onChange={set("bid_due_date")} /></label>
              <label className="wide">Site address<input value={form.address} onChange={set("address")} placeholder="e.g. 616 Hartman Lane" /></label>
            </div>
            {staged.length > 0 && (
              <div className="dx-staged-card" aria-label="Staged PDF files">
                <span className="dx-staged-badge">PDF</span>
                <div className="dx-staged-meta">
                  <strong title={staged.map((f) => f.name).join(", ")}>
                    {staged.length === 1 ? staged[0].name : `${staged.length} PDFs staged`}
                  </strong>
                  <small>
                    {formatMb(staged.reduce((s, f) => s + f.size, 0))} · Ready for {form.trade === "roofing" ? "Roofing" : "Drywall"} pipeline
                  </small>
                </div>
                <button type="button" className="dx-staged-change" onClick={() => setStep("upload")}>Change</button>
              </div>
            )}
            {error && <div className="dx-error" role="alert">{error}</div>}
            <footer className="dx-foot-split">
              <button type="button" className="dx-btn quiet" onClick={() => setStep("upload")}>← Back to PDF</button>
              <button className="dx-btn primary-cta" disabled={busy}>
                {busy ? "Creating…" : (staged.length ? "Create & start processing" : "Create project")} <DashIcon name="arrow" size={14} />
              </button>
            </footer>
          </form>
        ) : (
          <>
            <UploadPill state={state} sent={sent} saved={saved} filename={queue[index]?.name || ""}
              onFiles={(files) => addFiles(files, project)} onDone={finished} />
            {state !== "done" && (
              <p className="dx-vector">
                {project.trade === "roofing"
                  ? "Roofing plans, details, assembly schedules & specifications (PDF)"
                  : "Vector PDFs only"}
              </p>
            )}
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
            {uploaded.length > 0 && <ProcessList key={uploaded.length} projectId={project.id} trade={project.trade} onSettled={setSettled} />}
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
