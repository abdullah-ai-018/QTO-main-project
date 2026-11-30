"use client";

import { useEffect, useRef, useState } from "react";

export interface ValuePromptProps {
  title: string;
  message: string;
  placeholder: string;
  examples: string[];
  initial?: string;
  submitLabel: string;
  /** Returns an error message to show, or null when the value is accepted. */
  onSubmit: (value: string) => string | null;
  onCancel: () => void;
}

/** The app's own question box (not the browser's): one field, examples, Enter to accept, Escape to cancel. */
export default function ValuePrompt({ title, message, placeholder, examples, initial = "", submitLabel, onSubmit, onCancel }: ValuePromptProps) {
  const [value, setValue] = useState(initial);
  const [problem, setProblem] = useState("");
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => { field.current?.focus(); field.current?.select(); }, []);

  function submit() {
    const error = onSubmit(value.trim());
    if (error) setProblem(error);
  }

  return (
    <div className="po-backdrop" role="dialog" aria-modal="true" aria-label={title}
      onKeyDown={(e) => { if (e.key === "Escape") onCancel(); }} onClick={onCancel}>
      <form className="po-card vp-card" onClick={(e) => e.stopPropagation()}
        onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <h2>{title}</h2>
        <p className="small muted" style={{ margin: 0 }}>{message}</p>
        <input ref={field} value={value} placeholder={placeholder} aria-label={title} className="vp-input"
          onChange={(e) => { setValue(e.target.value); setProblem(""); }} />
        <p className="xs muted" style={{ margin: 0 }}>For example: {examples.join("  ·  ")}</p>
        {problem && <p className="xs error" role="alert" style={{ margin: 0 }}>{problem}</p>}
        <div className="vp-actions">
          <button type="button" className="small" onClick={onCancel}>Cancel</button>
          <button type="submit" className="small primary" disabled={!value.trim()}>{submitLabel}</button>
        </div>
      </form>
    </div>
  );
}
