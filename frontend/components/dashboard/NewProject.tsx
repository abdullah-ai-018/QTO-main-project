"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, uploadWithProgress, useAuthedImage } from "@/lib/api";
import { usePopup } from "@/lib/popup";
import type { ProcessingGate, Project, Sheet } from "@/lib/types";
import DashIcon from "./Icons";
import ProcessList from "./ProcessList";
import "./new-project.css";

interface Props {
  initialFiles?: File[];
  onClose: (created: boolean) => void;
  onOpen: (project: Project, uploaded: boolean) => void;
  fullPage?: boolean;
}

type Step = 1 | 2 | 3;

const isPdf = (f: File) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf");

function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function SheetThumbPreview({ sheet }: { sheet: Sheet }) {
  const url = useAuthedImage(`/sheets/${sheet.id}/thumbnail`);
  return (
    <div style={{
      position: "relative",
      borderRadius: "8px",
      overflow: "hidden",
      border: "1px solid #e5e7eb",
      background: "white",
      transition: "all 0.2s",
      cursor: "pointer"
    }}
    onMouseEnter={(e) => {
      e.currentTarget.style.transform = "translateY(-4px)";
      e.currentTarget.style.boxShadow = "0 8px 16px rgba(0,0,0,0.1)";
    }}
    onMouseLeave={(e) => {
      e.currentTarget.style.transform = "translateY(0)";
      e.currentTarget.style.boxShadow = "none";
    }}
    >
      <div style={{
        aspectRatio: "1",
        background: "#f9fafb",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        overflow: "hidden"
      }}>
        {url ? (
          <img 
            src={url} 
            alt={sheet.number || `Page ${sheet.page_index + 1}`}
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover"
            }}
          />
        ) : (
          <div style={{
            width: "40px",
            height: "40px",
            border: "3px solid #e5e7eb",
            borderTopColor: "#667eea",
            borderRadius: "50%",
            animation: "spin 1s linear infinite"
          }} />
        )}
      </div>
      <div style={{
        padding: "10px 12px",
        borderTop: "1px solid #e5e7eb"
      }}>
        <div style={{
          fontSize: "13px",
          fontWeight: "600",
          color: "#111827",
          marginBottom: "4px",
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap"
        }}>
          {sheet.number || `Page ${sheet.page_index + 1}`}
        </div>
        <div style={{
          fontSize: "12px",
          color: "#6b7280",
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap"
        }}>
          {sheet.title || "Untitled"}
        </div>
      </div>
    </div>
  );
}

/** Three-step wizard: 1. Project Details -> 2. Upload Drawings -> 3. Review & AI Processing. */
export default function NewProject({ initialFiles = [], onClose, onOpen, fullPage = false }: Props) {
  const [step, setStep] = useState<Step>(1);
  const [project, setProject] = useState<Project | null>(null);
  const [form, setForm] = useState({ name: "", client: "", address: "", bid_due_date: "" });
  const [team, setTeam] = useState<{ email: string; password: string }[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [selectedFiles, setSelectedFiles] = useState<File[]>(() => initialFiles.filter(isPdf));
  const [over, setOver] = useState(false);
  const filePicker = useRef<HTMLInputElement>(null);

  const [uploading, setUploading] = useState(false);
  const [uploadIndex, setUploadIndex] = useState(0);
  const [uploadPct, setUploadPct] = useState(0);
  const [uploadedNames, setUploadedNames] = useState<string[]>([]);
  const [settled, setSettled] = useState(false);
  const [gatePct, setGatePct] = useState(15);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [opening, setOpening] = useState(false);

  const locked = busy || uploading;
  const close = () => { if (!locked) onClose(!!project); };
  const box = usePopup<HTMLDivElement>(close);
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value });

  function pickFiles(files: FileList | File[] | null) {
    const arr = Array.from(files || []);
    const pdfs = arr.filter(isPdf);
    if (!pdfs.length) {
      if (arr.length) setError("Only PDF drawing sets are supported.");
      return;
    }
    setError("");
    setSelectedFiles((prev) => {
      const seen = new Set(prev.map((f) => `${f.name}:${f.size}`));
      return [...prev, ...pdfs.filter((f) => !seen.has(`${f.name}:${f.size}`))];
    });
  }

  const runUploads = useCallback(async (target: Project, files: File[]) => {
    if (!files.length) return;
    setError("");
    setStep(3);
    setUploading(true);
    setSettled(false);
    setUploadedNames([]);
    setGatePct(5);
    const done: string[] = [];
    for (let i = 0; i < files.length; i += 1) {
      const file = files[i];
      setUploadIndex(i);
      setUploadPct(0);
      const data = new FormData();
      data.append("file", file);
      try {
        await uploadWithProgress(`/projects/${target.id}/files`, data, (pct) => {
          setUploadPct(pct);
          const overall = Math.round(((i + pct / 100) / files.length) * 35);
          setGatePct(Math.max(5, overall));
        });
        done.push(file.name);
        setUploadedNames([...done]);
      } catch (e) {
        setError(`${file.name}: ${(e as Error).message}`);
        setUploading(false);
        return;
      }
    }
    setUploading(false);
  }, []);

  // Poll processing percentage + rendered sheets while Step 3 is open.
  useEffect(() => {
    if (step !== 3 || !project || uploading) return;
    let live = true;
    const poll = async () => {
      try {
        const [gate, s] = await Promise.all([
          api<ProcessingGate>(`/projects/${project.id}/processing`),
          api<Sheet[]>(`/projects/${project.id}/sheets`),
        ]);
        if (!live) return;
        setSheets(s);
        const steps = gate.files.flatMap((f) => f.steps);
        if (gate.processing_done) {
          setGatePct(100);
        } else if (steps.length) {
          const doneCount = steps.filter((st) => st.state === "done").length;
          const activeBonus = steps.some((st) => st.state === "running") ? 0.5 : 0;
          setGatePct(Math.min(96, Math.max(35, Math.round(35 + ((doneCount + activeBonus) / steps.length) * 65))));
        }
      } catch {
        /* retry on next poll */
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 2000);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [step, project, uploading]);

  async function submitDetails(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    if (project) {
      setStep(2);
      return;
    }
    setBusy(true);
    try {
      const members = team.filter((m) => m.email.trim() || m.password);
      const made = await api<Project>("/projects", { body: { ...form, bid_due_date: form.bid_due_date || null, members } });
      setProject(made);
      if (selectedFiles.length) {
        await runUploads(made, selectedFiles);
      } else {
        setStep(2);
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const totalSize = useMemo(() => selectedFiles.reduce((acc, f) => acc + f.size, 0), [selectedFiles]);

  // The same wizard can run as a full page or inside the legacy modal.
  return (
    <main className={fullPage ? `np-full np-full-step-${step}` : undefined} style={fullPage ? undefined : { padding: "24px" }}>
      {fullPage && (
        <div className="np-full-brand">
          <img src="/assistant-logo-cl.png" alt="" />
          <span>CONTRACTORS<b>LIST</b><small>AI QUANTITY TAKEOFF</small></span>
        </div>
      )}
      <div className={fullPage ? "np-full-inner" : undefined}>
      {/* Header */}
      <div className={fullPage ? "np-heading" : undefined} style={{ 
        display: "flex",
        justifyContent: "space-between",
        alignItems: "center",
        marginBottom: "24px",
        paddingBottom: "16px",
        borderBottom: "2px solid #f3f4f6"
      }}>
        <div>
          <h2 style={{ 
            fontSize: "24px", 
            fontWeight: "700", 
            color: "#111827",
            margin: "0 0 4px 0"
          }}>
            {project ? project.name : "Create New Project"}
          </h2>
          <p style={{ 
            fontSize: "14px", 
            color: "#6b7280",
            margin: 0
          }}>
            {step === 1 ? "Let's start by adding your project details"
              : step === 2 ? "Upload your construction drawings and plans"
              : "AI is processing your drawings"}
          </p>
        </div>
        {!fullPage && <button
          onClick={() => !locked && close()}
          disabled={locked}
          style={{
            width: "32px",
            height: "32px",
            borderRadius: "6px",
            border: "none",
            background: "transparent",
            color: "#9ca3af",
            cursor: locked ? "not-allowed" : "pointer",
            fontSize: "24px",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            transition: "all 0.2s"
          }}
          onMouseEnter={(e) => !locked && (e.currentTarget.style.background = "#f3f4f6")}
          onMouseLeave={(e) => (e.currentTarget.style.background = "transparent")}
        >
          ×
        </button>}
      </div>

      {/* Progress Steps */}
      <div className={fullPage ? "np-progress" : undefined} style={{ 
        display: "flex",
        justifyContent: "space-between",
        marginBottom: "32px",
        position: "relative"
      }}>
        {/* Progress Line */}
        <div style={{
          position: "absolute",
          top: "20px",
          left: "0",
          right: "0",
          height: "2px",
          background: "#e5e7eb",
          zIndex: 0
        }}>
          <div style={{
            height: "100%",
            background: "linear-gradient(90deg, #667eea, #764ba2)",
            width: step === 1 ? "0%" : step === 2 ? "50%" : "100%",
            transition: "width 0.4s ease"
          }} />
        </div>

        {[
          { num: 1, title: "Details", desc: "Basic info" },
          { num: 2, title: "Upload", desc: "PDF files" },
          { num: 3, title: "Process", desc: "AI analysis" }
        ].map((s) => (
          <div key={s.num} style={{ 
            display: "flex", 
            flexDirection: "column", 
            alignItems: "center",
            flex: 1,
            position: "relative",
            zIndex: 1
          }}>
            <div style={{
              width: "42px",
              height: "42px",
              borderRadius: "50%",
              background: step >= s.num ? "linear-gradient(135deg, #667eea, #764ba2)" : "#e5e7eb",
              color: "white",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              fontSize: "16px",
              fontWeight: "600",
              boxShadow: step === s.num ? "0 4px 12px rgba(102, 126, 234, 0.4)" : "none",
              transition: "all 0.3s"
            }}>
              {step > s.num ? "✓" : s.num}
            </div>
            <div style={{ marginTop: "8px", textAlign: "center" }}>
              <div style={{ fontSize: "13px", fontWeight: "600", color: step >= s.num ? "#111827" : "#9ca3af" }}>
                {s.title}
              </div>
              <div style={{ fontSize: "11px", color: "#9ca3af" }}>
                {s.desc}
              </div>
            </div>
          </div>
        ))}
      </div>

      {/* Step Content */}
      <div style={{ minHeight: "300px" }}>
        {renderStepContent()}
      </div>
      </div>
    </main>
  );

  // Original modal mode
  function renderStepContent() {
    if (step === 1) {
      return (
        <form onSubmit={submitDetails} style={{ display: "flex", flexDirection: "column", gap: "24px" }}>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "20px" }}>
            <label style={{ 
              display: "flex", 
              flexDirection: "column", 
              gap: "8px",
              gridColumn: "1 / -1"
            }}>
              <span style={{ 
                fontSize: "14px", 
                fontWeight: "600", 
                color: "#374151" 
              }}>
                Project Name <span style={{ color: "#ef4444" }}>*</span>
              </span>
              <input 
                required 
                autoFocus 
                value={form.name} 
                onChange={set("name")} 
                placeholder="e.g. Lahore Office Building"
                style={{
                  padding: "12px 16px",
                  fontSize: "15px",
                  border: "2px solid #e5e7eb",
                  borderRadius: "8px",
                  outline: "none",
                  transition: "all 0.2s",
                  fontFamily: "inherit"
                }}
                onFocus={(e) => e.target.style.borderColor = "#667eea"}
                onBlur={(e) => e.target.style.borderColor = "#e5e7eb"}
              />
            </label>
            
            <label style={{ 
              display: "flex", 
              flexDirection: "column", 
              gap: "8px"
            }}>
              <span style={{ 
                fontSize: "14px", 
                fontWeight: "600", 
                color: "#374151" 
              }}>
                Client / GC
              </span>
              <input 
                value={form.client} 
                onChange={set("client")} 
                placeholder="Optional"
                style={{
                  padding: "12px 16px",
                  fontSize: "15px",
                  border: "2px solid #e5e7eb",
                  borderRadius: "8px",
                  outline: "none",
                  transition: "all 0.2s",
                  fontFamily: "inherit"
                }}
                onFocus={(e) => e.target.style.borderColor = "#667eea"}
                onBlur={(e) => e.target.style.borderColor = "#e5e7eb"}
              />
            </label>
            
            <label style={{ 
              display: "flex", 
              flexDirection: "column", 
              gap: "8px"
            }}>
              <span style={{ 
                fontSize: "14px", 
                fontWeight: "600", 
                color: "#374151" 
              }}>
                Bid Due Date
              </span>
              <input 
                type="date" 
                value={form.bid_due_date} 
                onChange={set("bid_due_date")}
                style={{
                  padding: "12px 16px",
                  fontSize: "15px",
                  border: "2px solid #e5e7eb",
                  borderRadius: "8px",
                  outline: "none",
                  transition: "all 0.2s",
                  fontFamily: "inherit"
                }}
                onFocus={(e) => e.target.style.borderColor = "#667eea"}
                onBlur={(e) => e.target.style.borderColor = "#e5e7eb"}
              />
            </label>
            
            <label style={{ 
              display: "flex", 
              flexDirection: "column", 
              gap: "8px",
              gridColumn: "1 / -1"
            }}>
              <span style={{ 
                fontSize: "14px", 
                fontWeight: "600", 
                color: "#374151" 
              }}>
                Location / Site Address
              </span>
              <input 
                value={form.address} 
                onChange={set("address")} 
                placeholder="e.g. Lahore, Pakistan"
                style={{
                  padding: "12px 16px",
                  fontSize: "15px",
                  border: "2px solid #e5e7eb",
                  borderRadius: "8px",
                  outline: "none",
                  transition: "all 0.2s",
                  fontFamily: "inherit"
                }}
                onFocus={(e) => e.target.style.borderColor = "#667eea"}
                onBlur={(e) => e.target.style.borderColor = "#e5e7eb"}
              />
            </label>
          </div>

          {error && (
            <div style={{
              padding: "12px 16px",
              background: "#fef2f2",
              border: "1px solid #fecaca",
              borderRadius: "8px",
              color: "#991b1b",
              fontSize: "14px"
            }} role="alert">
              {error}
            </div>
          )}
          
          <div style={{ 
            display: "flex", 
            justifyContent: "flex-end", 
            gap: "12px",
            marginTop: "8px"
          }}>
            <button 
              type="button" 
              onClick={() => !locked && close()} 
              disabled={locked}
              style={{
                padding: "12px 24px",
                fontSize: "15px",
                fontWeight: "600",
                border: "2px solid #e5e7eb",
                borderRadius: "8px",
                background: "white",
                color: "#6b7280",
                cursor: locked ? "not-allowed" : "pointer",
                opacity: locked ? 0.5 : 1,
                transition: "all 0.2s",
                fontFamily: "inherit"
              }}
              onMouseEnter={(e) => !locked && (e.currentTarget.style.background = "#f9fafb")}
              onMouseLeave={(e) => (e.currentTarget.style.background = "white")}
            >
              Cancel
            </button>
            <button 
              type="submit"
              disabled={busy}
              style={{
                padding: "12px 32px",
                fontSize: "15px",
                fontWeight: "600",
                border: "none",
                borderRadius: "8px",
                background: busy ? "#9ca3af" : "linear-gradient(135deg, #667eea, #764ba2)",
                color: "white",
                cursor: busy ? "not-allowed" : "pointer",
                transition: "all 0.2s",
                boxShadow: busy ? "none" : "0 4px 12px rgba(102, 126, 234, 0.3)",
                fontFamily: "inherit"
              }}
              onMouseEnter={(e) => !busy && (e.currentTarget.style.transform = "translateY(-1px)")}
              onMouseLeave={(e) => (e.currentTarget.style.transform = "translateY(0)")}
            >
              {busy ? "Saving..." : "Continue →"}
            </button>
          </div>
        </form>
      );
    }

    if (step === 2 && project) {
      return (
        <div style={{ display: "flex", flexDirection: "column", gap: "24px" }}>
          <div
            role="button"
            tabIndex={0}
            onClick={() => filePicker.current?.click()}
            onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); filePicker.current?.click(); } }}
            onDragOver={(e) => { e.preventDefault(); setOver(true); }}
            onDragLeave={() => setOver(false)}
            onDrop={(e) => { e.preventDefault(); setOver(false); pickFiles(e.dataTransfer.files); }}
            style={{
              border: `2px dashed ${over ? "#667eea" : "#d1d5db"}`,
              borderRadius: "12px",
              padding: "48px 32px",
              textAlign: "center",
              cursor: "pointer",
              background: over ? "linear-gradient(135deg, rgba(102, 126, 234, 0.05), rgba(118, 75, 162, 0.05))" : "#fafbfc",
              transition: "all 0.3s",
              outline: "none"
            }}
          >
            <div style={{
              width: "64px",
              height: "64px",
              margin: "0 auto 20px",
              borderRadius: "50%",
              background: "linear-gradient(135deg, #667eea, #764ba2)",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              boxShadow: "0 8px 16px rgba(102, 126, 234, 0.3)"
            }} aria-hidden="true">
              <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="white" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                <polyline points="17 8 12 3 7 8" />
                <line x1="12" y1="3" x2="12" y2="15" />
              </svg>
            </div>
            <h3 style={{ 
              fontSize: "20px", 
              fontWeight: "600", 
              color: "#111827",
              margin: "0 0 8px 0"
            }}>
              Drag & drop your drawings here
            </h3>
            <p style={{ 
              fontSize: "15px", 
              color: "#6b7280",
              margin: "0 0 20px 0"
            }}>
              or click to browse PDF plan sets
            </p>
            <div style={{ 
              display: "flex", 
              gap: "8px", 
              justifyContent: "center",
              flexWrap: "wrap"
            }}>
              {["PDF", "DWG", "DXF", "PNG", "JPG"].map(format => (
                <span key={format} style={{
                  padding: "4px 12px",
                  background: "white",
                  border: "1px solid #e5e7eb",
                  borderRadius: "6px",
                  fontSize: "12px",
                  fontWeight: "600",
                  color: "#6b7280"
                }}>
                  {format}
                </span>
              ))}
            </div>
            <input 
              ref={filePicker} 
              type="file" 
              accept="application/pdf,.pdf" 
              multiple 
              hidden 
              onChange={(e) => { pickFiles(e.target.files); e.target.value = ""; }} 
            />
          </div>

          {selectedFiles.length > 0 && (
            <div style={{
              background: "#fafbfc",
              border: "1px solid #e5e7eb",
              borderRadius: "12px",
              padding: "20px"
            }}>
              <div style={{
                fontSize: "14px",
                fontWeight: "600",
                color: "#374151",
                marginBottom: "12px",
                display: "flex",
                alignItems: "center",
                gap: "8px"
              }}>
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <path d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"/>
                </svg>
                Selected Files ({selectedFiles.length})
              </div>
              <ul style={{ 
                listStyle: "none", 
                padding: 0, 
                margin: 0,
                display: "flex",
                flexDirection: "column",
                gap: "8px"
              }}>
                {selectedFiles.map((f, idx) => (
                  <li key={`${f.name}-${idx}`} style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    padding: "12px 16px",
                    background: "white",
                    borderRadius: "8px",
                    border: "1px solid #e5e7eb"
                  }}>
                    <div style={{ display: "flex", alignItems: "center", gap: "12px", flex: 1, minWidth: 0 }}>
                      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#667eea" strokeWidth="2">
                        <path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/>
                        <polyline points="14 2 14 8 20 8"/>
                      </svg>
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ 
                          fontSize: "14px", 
                          fontWeight: "500",
                          color: "#111827",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                          whiteSpace: "nowrap"
                        }}>
                          {f.name}
                        </div>
                        <div style={{ fontSize: "12px", color: "#9ca3af" }}>
                          {formatBytes(f.size)}
                        </div>
                      </div>
                    </div>
                    <button 
                      type="button" 
                      onClick={() => setSelectedFiles(selectedFiles.filter((_, j) => j !== idx))} 
                      aria-label="Remove file"
                      style={{
                        width: "28px",
                        height: "28px",
                        borderRadius: "6px",
                        border: "none",
                        background: "transparent",
                        color: "#9ca3af",
                        cursor: "pointer",
                        fontSize: "18px",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        transition: "all 0.2s",
                        flexShrink: 0
                      }}
                      onMouseEnter={(e) => {
                        e.currentTarget.style.background = "#fef2f2";
                        e.currentTarget.style.color = "#ef4444";
                      }}
                      onMouseLeave={(e) => {
                        e.currentTarget.style.background = "transparent";
                        e.currentTarget.style.color = "#9ca3af";
                      }}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
              <div style={{
                marginTop: "12px",
                padding: "12px",
                background: "linear-gradient(135deg, rgba(102, 126, 234, 0.1), rgba(118, 75, 162, 0.1))",
                borderRadius: "8px",
                fontSize: "13px",
                color: "#667eea",
                fontWeight: "500"
              }}>
                Total: {formatBytes(totalSize)}
              </div>
            </div>
          )}

          {error && (
            <div style={{
              padding: "12px 16px",
              background: "#fef2f2",
              border: "1px solid #fecaca",
              borderRadius: "8px",
              color: "#991b1b",
              fontSize: "14px"
            }} role="alert">
              {error}
            </div>
          )}
          
          <div style={{ 
            display: "flex", 
            justifyContent: "space-between", 
            gap: "12px",
            marginTop: "8px"
          }}>
            <button 
              type="button" 
              onClick={() => setStep(1)}
              style={{
                padding: "12px 24px",
                fontSize: "15px",
                fontWeight: "600",
                border: "2px solid #e5e7eb",
                borderRadius: "8px",
                background: "white",
                color: "#6b7280",
                cursor: "pointer",
                transition: "all 0.2s",
                fontFamily: "inherit",
                display: "flex",
                alignItems: "center",
                gap: "6px"
              }}
              onMouseEnter={(e) => (e.currentTarget.style.background = "#f9fafb")}
              onMouseLeave={(e) => (e.currentTarget.style.background = "white")}
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M19 12H5M12 19l-7-7 7-7"/>
              </svg>
              Back
            </button>
            <button 
              type="button" 
              disabled={!selectedFiles.length} 
              onClick={() => void runUploads(project, selectedFiles)}
              style={{
                padding: "12px 32px",
                fontSize: "15px",
                fontWeight: "600",
                border: "none",
                borderRadius: "8px",
                background: !selectedFiles.length ? "#e5e7eb" : "linear-gradient(135deg, #667eea, #764ba2)",
                color: !selectedFiles.length ? "#9ca3af" : "white",
                cursor: !selectedFiles.length ? "not-allowed" : "pointer",
                transition: "all 0.2s",
                boxShadow: !selectedFiles.length ? "none" : "0 4px 12px rgba(102, 126, 234, 0.3)",
                fontFamily: "inherit"
              }}
              onMouseEnter={(e) => selectedFiles.length && (e.currentTarget.style.transform = "translateY(-1px)")}
              onMouseLeave={(e) => (e.currentTarget.style.transform = "translateY(0)")}
            >
              Upload & Continue ({selectedFiles.length}) →
            </button>
          </div>
        </div>
      );
    }

    if (step === 3 && project) {
      return (
        <div style={{ display: "flex", flexDirection: "column", gap: "24px" }}>
          {/* Progress Section */}
          <div className="np-process-panel" style={{
            background: "linear-gradient(135deg, rgba(102, 126, 234, 0.08), rgba(118, 75, 162, 0.08))",
            border: "1px solid rgba(102, 126, 234, 0.2)",
            borderRadius: "12px",
            padding: "24px",
            position: "relative",
            overflow: "hidden"
          }}>
            {/* Animated background */}
            {!settled && (
              <div style={{
                position: "absolute",
                top: 0,
                left: 0,
                right: 0,
                bottom: 0,
                background: `linear-gradient(90deg, transparent, rgba(255,255,255,0.3), transparent)`,
                animation: "shimmer 2s infinite",
                pointerEvents: "none"
              }} />
            )}
            
            <div style={{ 
              display: "flex", 
              justifyContent: "space-between", 
              alignItems: "center",
              marginBottom: "16px",
              position: "relative",
              zIndex: 1
            }}>
              <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
                {uploading ? (
                  <div style={{
                    width: "40px",
                    height: "40px",
                    borderRadius: "50%",
                    border: "3px solid #e5e7eb",
                    borderTopColor: "#667eea",
                    animation: "spin 1s linear infinite"
                  }} />
                ) : settled ? (
                  <div style={{
                    width: "40px",
                    height: "40px",
                    borderRadius: "50%",
                    background: "linear-gradient(135deg, #10b981, #059669)",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    color: "white",
                    fontSize: "20px"
                  }}>
                    ✓
                  </div>
                ) : (
                  <div style={{
                    width: "40px",
                    height: "40px",
                    borderRadius: "50%",
                    background: "linear-gradient(135deg, #667eea, #764ba2)",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    animation: "pulse 2s cubic-bezier(0.4, 0, 0.6, 1) infinite"
                  }}>
                    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="white" strokeWidth="2">
                      <path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z"/>
                    </svg>
                  </div>
                )}
                
                <div>
                  <div style={{ 
                    fontSize: "16px", 
                    fontWeight: "600",
                    color: "#111827",
                    marginBottom: "4px"
                  }}>
                    {uploading
                      ? `Uploading ${selectedFiles[uploadIndex]?.name || "PDF"}...`
                      : settled
                        ? `All ${sheets.length} pages ready for takeoff`
                        : "Processing Drawings with AI…"}
                  </div>
                  {selectedFiles.length > 0 && (
                    <div style={{ fontSize: "13px", color: "#6b7280" }}>
                      {selectedFiles.length} {selectedFiles.length === 1 ? "file" : "files"} ({formatBytes(totalSize)})
                    </div>
                  )}
                </div>
              </div>
              
              <div style={{
                fontSize: "24px",
                fontWeight: "700",
                color: settled ? "#10b981" : "#667eea",
                fontFamily: "monospace"
              }}>
                {settled ? "100%" : `${gatePct}%`}
              </div>
            </div>
            
            {/* Progress Bar */}
            <div style={{
              height: "8px",
              background: "rgba(255, 255, 255, 0.5)",
              borderRadius: "999px",
              overflow: "hidden",
              position: "relative",
              zIndex: 1
            }}>
              <div style={{
                height: "100%",
                background: settled 
                  ? "linear-gradient(90deg, #10b981, #059669)" 
                  : "linear-gradient(90deg, #667eea, #764ba2)",
                width: `${settled ? 100 : gatePct}%`,
                transition: "width 0.5s ease",
                borderRadius: "999px",
                boxShadow: settled 
                  ? "0 0 10px rgba(16, 185, 129, 0.5)"
                  : "0 0 10px rgba(102, 126, 234, 0.5)"
              }} />
            </div>

            {uploading && (
              <div style={{
                marginTop: "12px",
                fontSize: "13px",
                color: "#6b7280",
                position: "relative",
                zIndex: 1
              }}>
                File {uploadIndex + 1} of {selectedFiles.length} • {uploadPct}% complete
              </div>
            )}
          </div>

          {selectedFiles.length > 0 && (
            <section className="np-file-status" aria-label="Uploaded PDF files">
              <div className="np-file-status-head">
                <strong>PDF files</strong>
                <span>{uploadedNames.length} of {selectedFiles.length} uploaded</span>
              </div>
              <ul>
                {selectedFiles.map((file, index) => {
                  const complete = uploadedNames.includes(file.name);
                  const current = uploading && uploadIndex === index;
                  return (
                    <li key={`${file.name}-${file.size}`}>
                      <span className={`np-file-status-dot ${complete ? "complete" : current ? "current" : "queued"}`} aria-hidden="true">
                        {complete ? "✓" : ""}
                      </span>
                      <span className="np-file-status-name" title={file.name}>{file.name}</span>
                      <span className="np-file-status-label">{complete ? "Uploaded" : current ? `Uploading ${uploadPct}%` : "Queued"}</span>
                    </li>
                  );
                })}
              </ul>
            </section>
          )}

          {/* Processing List */}
          {uploadedNames.length > 0 && (
            <ProcessList key={uploadedNames.length} projectId={project.id} onSettled={setSettled} />
          )}

          {/* Sheet Preview Grid */}
          {sheets.length > 0 && (
            <div>
              <div style={{
                fontSize: "14px",
                fontWeight: "600",
                color: "#374151",
                marginBottom: "16px",
                display: "flex",
                alignItems: "center",
                gap: "8px"
              }}>
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <rect x="3" y="3" width="18" height="18" rx="2"/>
                  <path d="M3 9h18M9 21V9"/>
                </svg>
                Rendered Pages ({sheets.length})
              </div>
              <div style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(140px, 1fr))",
                gap: "16px"
              }} aria-label="Rendered pages preview">
                {sheets.map((s) => <SheetThumbPreview key={s.id} sheet={s} />)}
              </div>
            </div>
          )}

          {error && (
            <div style={{
              padding: "12px 16px",
              background: "#fef2f2",
              border: "1px solid #fecaca",
              borderRadius: "8px",
              color: "#991b1b",
              fontSize: "14px",
              display: "flex",
              alignItems: "center",
              gap: "8px"
            }} role="alert">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <circle cx="12" cy="12" r="10"/>
                <line x1="12" y1="8" x2="12" y2="12"/>
                <line x1="12" y1="16" x2="12.01" y2="16"/>
              </svg>
              {error}
            </div>
          )}
          
          <div style={{ 
            display: "flex", 
            justifyContent: "flex-end",
            marginTop: "8px"
          }}>
            <button
              type="button"
              disabled={uploading || opening || !settled}
              onClick={() => { setOpening(true); onOpen(project, true); }}
              style={{
                padding: "14px 36px",
                fontSize: "16px",
                fontWeight: "600",
                border: "none",
                borderRadius: "8px",
                background: (uploading || opening || !settled) 
                  ? "#e5e7eb" 
                  : "linear-gradient(135deg, #10b981, #059669)",
                color: (uploading || opening || !settled) ? "#9ca3af" : "white",
                cursor: (uploading || opening || !settled) ? "not-allowed" : "pointer",
                transition: "all 0.2s",
                boxShadow: (uploading || opening || !settled) 
                  ? "none" 
                  : "0 4px 12px rgba(16, 185, 129, 0.3)",
                fontFamily: "inherit",
                display: "flex",
                alignItems: "center",
                gap: "8px"
              }}
              onMouseEnter={(e) => {
                if (!uploading && !opening && settled) {
                  e.currentTarget.style.transform = "translateY(-2px)";
                  e.currentTarget.style.boxShadow = "0 6px 16px rgba(16, 185, 129, 0.4)";
                }
              }}
              onMouseLeave={(e) => {
                e.currentTarget.style.transform = "translateY(0)";
                e.currentTarget.style.boxShadow = (uploading || opening || !settled) 
                  ? "none" 
                  : "0 4px 12px rgba(16, 185, 129, 0.3)";
              }}
            >
              {opening ? (
                <>
                  <div style={{
                    width: "16px",
                    height: "16px",
                    border: "2px solid rgba(255,255,255,0.3)",
                    borderTopColor: "white",
                    borderRadius: "50%",
                    animation: "spin 1s linear infinite"
                  }} />
                  Opening...
                </>
              ) : (
                <>
                  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                    <path d="M9 11l3 3L22 4"/>
                    <path d="M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11"/>
                  </svg>
                  Open Project ({sheets.length} pages) →
                </>
              )}
            </button>
          </div>

          {/* Add keyframe animations */}
          <style>{`
            @keyframes spin {
              to { transform: rotate(360deg); }
            }
            @keyframes pulse {
              0%, 100% { opacity: 1; }
              50% { opacity: 0.7; }
            }
            @keyframes shimmer {
              0% { transform: translateX(-100%); }
              100% { transform: translateX(100%); }
            }
          `}</style>
        </div>
      );
    }

    return null;
  }
}
