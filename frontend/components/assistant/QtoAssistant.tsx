"use client";

import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import RichText from "@/components/assistant/RichText";
import Icon from "@/components/layout/Icon";
import {
  ASSISTANT_NAME, FALLBACK_START, MAX_QUESTION_LENGTH, askAssistant, clearConversation, describeFailure,
  fetchAssistantStart, historyFor, loadConversation, messageId, saveConversation,
} from "@/lib/assistant";
import type { AssistantCitation, AssistantMessage, AssistantStatus } from "@/lib/types";

const LOGO_1X = "/qto-assistant-logo-96.png";
const LOGO_2X = "/qto-assistant-logo.png";
const NEUTRAL: AssistantStatus[] = ["no_answer", "out_of_scope", "other_trade"];
const NOTICE: AssistantStatus[] = ["unavailable", "not_ready"];

function SendIcon() {
  return (
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M21 3L10.5 13.5M21 3l-6.5 18-4-7.5L3 9.5z" />
    </svg>
  );
}

function DocIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6" />
    </svg>
  );
}

function Avatar() {
  return <img className="qa-avatar" src={LOGO_1X} srcSet={`${LOGO_1X} 1x, ${LOGO_2X} 2x`} alt="" width={28} height={28} />;
}

function Citation({ c, onOpen }: { c: AssistantCitation; onOpen: (c: AssistantCitation) => void }) {
  const detail = c.quote ? `${c.label}: "${c.quote}"` : c.label;
  if (!c.sheet_id) {
    return <span className="qa-cite is-static" title={detail} aria-label={`Source ${detail}`}><DocIcon />{c.label}</span>;
  }
  return (
    <button type="button" className="qa-cite" title={detail} aria-label={`Open source ${detail}`} onClick={() => onOpen(c)}>
      <DocIcon />{c.label}
    </button>
  );
}

function Bubble({ m, last, busy, onPick, onOpen, onRetry }: {
  m: AssistantMessage; last: boolean; busy: boolean;
  onPick: (text: string) => void; onOpen: (c: AssistantCitation) => void; onRetry: (m: AssistantMessage) => void;
}) {
  if (m.role === "user") {
    return <div className="qa-row is-user"><div className="qa-bubble">{m.content}</div></div>;
  }
  const tone = m.status && NEUTRAL.includes(m.status) ? " is-neutral" : m.status && NOTICE.includes(m.status) ? " is-notice" : "";
  return (
    <div className="qa-row is-assistant">
      <Avatar />
      <div className="qa-stack">
        <div className={`qa-bubble${tone}`}>
          <RichText text={m.content} />
          {m.note && <p className="qa-note">{m.note}</p>}
          {m.retry && last && !busy && (
            <button type="button" className="qa-retry" onClick={() => onRetry(m)}>Try again</button>
          )}
        </div>
        {!!m.citations?.length && (
          <div className="qa-cites" aria-label="Sources">
            {m.citations.map((c, i) => <Citation key={`${c.label}-${i}`} c={c} onOpen={onOpen} />)}
          </div>
        )}
        {last && !busy && !!m.suggestions?.length && (
          <div className="qa-chips" aria-label="Suggested questions">
            {m.suggestions.map((s) => <button key={s} type="button" className="qa-chip" onClick={() => onPick(s)}>{s}</button>)}
          </div>
        )}
      </div>
    </div>
  );
}

/** Corner assistant for a project: closed until the estimator opens it, answers only from the project's saved PDF context. */
export default function QtoAssistant() {
  const params = useParams<{ id?: string | string[]; sheetId?: string | string[] }>();
  const first = (v?: string | string[]) => (Array.isArray(v) ? v[0] : v);
  const projectId = first(params?.id);
  const sheetId = first(params?.sheetId);
  const router = useRouter();

  const [open, setOpen] = useState(false);
  const [shown, setShown] = useState(false); // The panel is built on the first open and then kept, so drafts and scroll survive.
  const [messages, setMessages] = useState<AssistantMessage[]>([]);
  const [hydrated, setHydrated] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [starting, setStarting] = useState(false);
  const [online, setOnline] = useState(true);
  const [slow, setSlow] = useState(false);

  const logRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const launcherRef = useRef<HTMLButtonElement>(null);
  const requestRef = useRef(0);
  const startRef = useRef(0);

  // Each project keeps its own conversation for this browser tab.
  useEffect(() => {
    if (!projectId) return;
    requestRef.current += 1;
    startRef.current += 1;
    setMessages(loadConversation(projectId));
    setDraft("");
    setBusy(false);
    setStarting(false);
    setHydrated(projectId);
  }, [projectId]);

  // Tell the estimator at once when the connection drops or comes back.
  useEffect(() => {
    const sync = () => setOnline(navigator.onLine);
    sync();
    window.addEventListener("online", sync);
    window.addEventListener("offline", sync);
    return () => {
      window.removeEventListener("online", sync);
      window.removeEventListener("offline", sync);
    };
  }, []);

  // After a few seconds of waiting, say that the answer is still being prepared.
  useEffect(() => {
    setSlow(false);
    if (!busy) return;
    const timer = setTimeout(() => setSlow(true), 8000);
    return () => clearTimeout(timer);
  }, [busy]);

  useEffect(() => {
    if (projectId && hydrated === projectId) saveConversation(projectId, messages);
  }, [messages, hydrated, projectId]);

  // First open (or after Clear chat): greet with the project's own welcome and suggestions.
  useEffect(() => {
    if (!open || !projectId || hydrated !== projectId || messages.length > 0 || starting) return;
    const token = ++startRef.current;
    setStarting(true);
    fetchAssistantStart(projectId, sheetId)
      .catch(() => FALLBACK_START)
      .then((start) => {
        if (token !== startRef.current) return;
        setMessages([{
          id: messageId(), role: "assistant", content: start.greeting, suggestions: start.suggestions,
          note: start.note, greeting: true, status: "answered",
        }]);
      })
      .finally(() => { if (token === startRef.current) setStarting(false); });
  }, [open, projectId, hydrated, messages.length, starting, sheetId]);

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, busy, starting, open]);

  useEffect(() => {
    if (open && !busy) inputRef.current?.focus();
  }, [open, busy]);

  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
  }, [draft, shown]);

  const toggle = () => {
    setShown(true);
    setOpen((o) => !o);
  };

  const close = useCallback(() => {
    setOpen(false);
    launcherRef.current?.focus();
  }, []);

  const clear = () => {
    if (!projectId) return;
    requestRef.current += 1;
    startRef.current += 1;
    clearConversation(projectId);
    setMessages([]);
    setBusy(false);
    setStarting(false);
    setDraft("");
  };

  const send = useCallback(async (raw: string, base?: AssistantMessage[]) => {
    const message = raw.trim().slice(0, MAX_QUESTION_LENGTH);
    if (!message || busy || !projectId) return;
    const history = historyFor(base ?? messages);
    const token = ++requestRef.current;
    setMessages((prev) => [...(base ?? prev), { id: messageId(), role: "user", content: message }]);
    setDraft("");
    setBusy(true);
    try {
      const reply = await askAssistant(projectId, message, sheetId, history);
      if (token !== requestRef.current) return;
      setMessages((prev) => [...prev, {
        id: messageId(), role: "assistant", content: reply.answer, status: reply.status,
        citations: reply.citations, suggestions: reply.suggestions,
      }]);
    } catch (error) {
      if (token !== requestRef.current) return;
      const failure = describeFailure(error);
      setMessages((prev) => [...prev, {
        id: messageId(), role: "assistant", content: failure.message, status: "unavailable",
        retry: failure.kind === "session" ? undefined : message,
      }]);
    } finally {
      if (token === requestRef.current) setBusy(false);
    }
  }, [busy, messages, projectId, sheetId]);

  // Remove the failed attempt (notice and question) and ask the same question again.
  const retry = (failed: AssistantMessage) => {
    if (!failed.retry) return;
    const index = messages.findIndex((m) => m.id === failed.id);
    void send(failed.retry, messages.slice(0, Math.max(index - 1, 0)));
  };

  const openCitation = (c: AssistantCitation) => {
    if (projectId && c.sheet_id) router.push(`/projects/${projectId}/sheets/${c.sheet_id}`);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      close();
    }
  };

  const onInputKey = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void send(draft);
    }
  };

  if (!projectId) return null;
  const nearLimit = draft.length >= MAX_QUESTION_LENGTH * 0.8;

  return (
    <div className="qa-root">
      {shown && (
        <section id="qto-assistant-panel" className="qa-panel" role="dialog" aria-label={ASSISTANT_NAME}
          aria-modal="false" hidden={!open} onKeyDown={onKeyDown}>
          <header className="qa-head">
            <img className="qa-head-logo" src={LOGO_1X} srcSet={`${LOGO_1X} 1x, ${LOGO_2X} 2x`} alt="" width={38} height={38} />
            <div className="qa-head-text">
              <strong>{ASSISTANT_NAME}</strong>
              <span>Drywall project assistant</span>
            </div>
            <button type="button" className="qa-icon-btn" aria-label="Clear chat" title="Clear chat"
              onClick={clear} disabled={busy || messages.length === 0}>
              <Icon name="trash" size={16} />
            </button>
            <button type="button" className="qa-icon-btn" aria-label="Close assistant" title="Close" onClick={close}>
              <Icon name="close" size={16} />
            </button>
          </header>

          {!online && (
            <div className="qa-offline" role="alert">You are offline. Messages will work again once you reconnect.</div>
          )}

          <div className="qa-log" ref={logRef} role="log" aria-live="polite" aria-relevant="additions" tabIndex={0}
            aria-label="Conversation">
            {messages.map((m, i) => (
              <Bubble key={m.id} m={m} last={i === messages.length - 1} busy={busy} onPick={(t) => void send(t)}
                onOpen={openCitation} onRetry={retry} />
            ))}
            {(busy || (starting && messages.length === 0)) && (
              <div className="qa-row is-assistant" role="status" aria-label={`${ASSISTANT_NAME} is typing`}>
                <Avatar />
                <div className="qa-bubble qa-typing">
                  <i aria-hidden /><i aria-hidden /><i aria-hidden />
                  <span className="qa-typing-text">
                    {busy ? (slow ? "Still working on it..." : `${ASSISTANT_NAME} is typing...`) : "Getting ready..."}
                  </span>
                </div>
              </div>
            )}
          </div>

          <form className="qa-form" onSubmit={(e) => { e.preventDefault(); void send(draft); }}>
            <div className="qa-field">
              <textarea ref={inputRef} rows={1} value={draft} maxLength={MAX_QUESTION_LENGTH} disabled={busy}
                placeholder="Ask about walls, materials, sheets..." aria-label="Your question"
                onChange={(e) => setDraft(e.target.value)} onKeyDown={onInputKey} />
              <button type="submit" className="qa-send" aria-label="Send question" title="Send"
                disabled={busy || !draft.trim()}>
                <SendIcon />
              </button>
            </div>
            <div className="qa-foot">
              <span>Answers come only from your project&apos;s PDFs and the walls you traced.</span>
              {nearLimit && (
                <span className={`qa-count${draft.length >= MAX_QUESTION_LENGTH ? " is-max" : ""}`} aria-live="polite">
                  {draft.length}/{MAX_QUESTION_LENGTH}
                </span>
              )}
            </div>
          </form>
        </section>
      )}

      <button ref={launcherRef} type="button" className={`qa-launcher${open ? " is-open" : ""}`}
        aria-label={open ? "Close QTO Assistant" : "Open QTO Assistant"} aria-expanded={open}
        aria-controls="qto-assistant-panel" title={ASSISTANT_NAME} onClick={toggle}>
        <img src={LOGO_1X} srcSet={`${LOGO_1X} 1x, ${LOGO_2X} 2x`} alt="" width={56} height={56} />
      </button>
    </div>
  );
}
