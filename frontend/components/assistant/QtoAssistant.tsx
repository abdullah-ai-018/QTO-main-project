"use client";

import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import AssistantHeights from "@/components/assistant/AssistantHeights";
import RichText from "@/components/assistant/RichText";
import Icon from "@/components/layout/Icon";
import {
  ASSISTANT_NAME, FALLBACK_START, MAX_QUESTION_LENGTH, askAssistant, clearConversation, describeFailure,
  fetchAssistantStart, historyFor, loadConversation, messageId, saveConversation,
} from "@/lib/assistant";
import { api } from "@/lib/api";
import type { AssistantCitation, AssistantMessage, AssistantStatus, Project, Trade } from "@/lib/types";

const LOGO_1X = "/assistant-logo-cl.png";
const LOGO_2X = "/assistant-logo-cl.png";
const LAUNCHER = 44; // the round button's size in px
const PANEL_W = 372;
const POS_KEY = "qto-assistant-position"; // remembered in this browser only; a missing or broken value means the default corner

type Pos = { x: number; y: number };

/** Keeps the button fully inside the window. */
function clampPos({ x, y }: Pos): Pos {
  return {
    x: Math.min(Math.max(8, x), window.innerWidth - LAUNCHER - 8),
    y: Math.min(Math.max(8, y), window.innerHeight - LAUNCHER - 8),
  };
}

/** The bottom right corner, low and tight so it stays in the page's margin. Pages keep that much free space under
 *  their content; the plan viewer has a status bar there, so the button sits just above it. */
function cornerPos(onSheet: boolean): Pos {
  return {
    x: document.documentElement.clientWidth - 12 - LAUNCHER, // inside the scrollbar
    y: window.innerHeight - (onSheet ? 34 : 16) - LAUNCHER,
  };
}

/** The panel opens next to the button: above it when there is room, below it otherwise, always inside the window.
 *  On a phone it is a sheet across the bottom of the screen, placed by the stylesheet alone. */
function panelPlace(pos: Pos): React.CSSProperties | undefined {
  if (window.innerWidth <= 520) return undefined;
  const height = Math.min(560, window.innerHeight - 168);
  const left = Math.min(Math.max(8, pos.x + LAUNCHER / 2 - PANEL_W / 2), window.innerWidth - PANEL_W - 8);
  let top = pos.y - height - 12;
  if (top < 8) top = pos.y + LAUNCHER + 12;
  top = Math.min(Math.max(8, top), window.innerHeight - height - 8);
  return { left, top, right: "auto", bottom: "auto" };
}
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

const DARK_1X = "/assistant-logo-cl.png";
const DARK_2X = "/assistant-logo-cl.png";

/** The assistant's logo in the colours of the theme: blue and white, or black and yellow. Both are in the page and
 * the theme shows one, so switching the theme recolours it at once. */
function Logo({ className, size }: { className?: string; size: number }) {
  return (
    <>
      <img className={`${className || ""} qa-logo-light`} src={LOGO_1X} srcSet={`${LOGO_1X} 1x, ${LOGO_2X} 2x`} alt=""
        width={size} height={size} draggable={false} />
      <img className={`${className || ""} qa-logo-dark`} src={DARK_1X} srcSet={`${DARK_1X} 1x, ${DARK_2X} 2x`} alt=""
        width={size} height={size} draggable={false} />
    </>
  );
}

function Avatar() {
  return <Logo className="qa-avatar" size={28} />;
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
        <AssistantHeights options={m.heightOptions || []} measure={m.measure || null} />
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
export default function QtoAssistant({ embedded = false }: { embedded?: boolean } = {}) {
  const params = useParams<{ id?: string | string[]; sheetId?: string | string[] }>();
  const first = (v?: string | string[]) => (Array.isArray(v) ? v[0] : v);
  const projectId = first(params?.id);
  const sheetId = first(params?.sheetId);
  const router = useRouter();

  const [open, setOpen] = useState(false);
  const [trade, setTrade] = useState<Trade | null>(null);
  const [shown, setShown] = useState(false); // The panel is built on the first open and then kept, so drafts and scroll survive.

  useEffect(() => {
    if (!projectId) { setTrade(null); return; }
    let live = true;
    api<Project>(`/projects/${projectId}`)
      .then((p) => { if (live) setTrade(p.trade || "drywall"); })
      .catch(() => { if (live) setTrade("drywall"); });
    return () => { live = false; };
  }, [projectId]);
  // Other parts of the page (the viewer's AI Assistant tab) open the panel with this event.
  useEffect(() => {
    const show = () => { setShown(true); setOpen(true); };
    window.addEventListener("qa:open", show);
    return () => window.removeEventListener("qa:open", show);
  }, []);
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

  const send = useCallback(async (raw: string, base?: AssistantMessage[], previous?: AssistantMessage["retryRequest"]) => {
    const message = raw.trim().slice(0, MAX_QUESTION_LENGTH);
    if (!message || busy || !projectId) return;
    const attempt = previous ?? { id: crypto.randomUUID(), sheetId, history: historyFor(base ?? messages) };
    const token = ++requestRef.current;
    setMessages((prev) => [...(base ?? prev), { id: messageId(), role: "user", content: message }]);
    setDraft("");
    setBusy(true);
    try {
      const reply = await askAssistant(projectId, message, attempt.sheetId, attempt.history, attempt.id);
      if (token !== requestRef.current) return;
      setMessages((prev) => [...prev, {
        id: messageId(), role: "assistant", content: reply.answer, status: reply.status,
        citations: reply.citations, suggestions: reply.suggestions, clarification: reply.clarification,
        heightOptions: reply.heightOptions, measure: reply.measure ?? null,
      }]);
    } catch (error) {
      if (token !== requestRef.current) return;
      const failure = describeFailure(error);
      setMessages((prev) => [...prev, {
        id: messageId(), role: "assistant", content: failure.message, status: "unavailable",
        retry: message, retryRequest: attempt,
      }]);
    } finally {
      if (token === requestRef.current) setBusy(false);
    }
  }, [busy, messages, projectId, sheetId]);

  // Remove the failed attempt (notice and question) and ask the same question again.
  const retry = (failed: AssistantMessage) => {
    if (!failed.retry) return;
    const index = messages.findIndex((m) => m.id === failed.id);
    void send(failed.retry, messages.slice(0, Math.max(index - 1, 0)), failed.retryRequest);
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

  // The button can be dragged anywhere on the screen; its place is kept for this browser.
  const [pos, setPos] = useState<Pos | null>(null);
  const drag = useRef<{ dx: number; dy: number; sx: number; sy: number; moved: boolean } | null>(null);
  const skipClick = useRef(false);
  // Where the estimator put it (null: the default corner). `pos` is that place fitted into the window as it is now.
  const wanted = useRef<Pos | null>(null);
  const onSheet = !!sheetId;
  useEffect(() => {
    let saved: Pos | null = null;
    try {
      const raw = window.localStorage.getItem(POS_KEY);
      if (raw) {
        const v = JSON.parse(raw) as Pos;
        if (Number.isFinite(v.x) && Number.isFinite(v.y)) saved = v;
      }
    } catch {
      saved = null; // storage can be blocked or hold junk: fall back to the corner
    }
    wanted.current = saved ?? wanted.current;
    const place = () => setPos(clampPos(wanted.current ?? cornerPos(onSheet)));
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [onSheet]);

  const onDown = (e: React.PointerEvent<HTMLButtonElement>) => {
    if (!pos || e.button !== 0) return;
    drag.current = { dx: e.clientX - pos.x, dy: e.clientY - pos.y, sx: e.clientX, sy: e.clientY, moved: false };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onMove = (e: React.PointerEvent<HTMLButtonElement>) => {
    const d = drag.current;
    if (!d) return;
    if (!d.moved && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) < 5) return; // a small shake is still a click
    d.moved = true;
    setPos(clampPos({ x: e.clientX - d.dx, y: e.clientY - d.dy }));
  };
  const onUp = () => {
    const d = drag.current;
    drag.current = null;
    if (!d?.moved || !pos) return;
    skipClick.current = true; // the click that follows the drag must not open the panel
    wanted.current = pos;
    try {
      window.localStorage.setItem(POS_KEY, JSON.stringify(pos));
    } catch {
      /* the place is only remembered where storage is allowed */
    }
  };
  const onLauncherClick = () => {
    if (skipClick.current) {
      skipClick.current = false;
      return;
    }
    toggle();
  };

  if (!projectId || trade === "roofing") return null;
  const nearLimit = draft.length >= MAX_QUESTION_LENGTH * 0.8;

  return (
    <div className={`qa-root${embedded ? " qa-embedded" : ""}`}>
      {shown && (
        <section id="qto-assistant-panel" className={`qa-panel${embedded ? " qa-embedded-panel" : ""}`} role="dialog" aria-label={ASSISTANT_NAME}
          aria-modal="false" hidden={!open} onKeyDown={onKeyDown} style={!embedded && pos ? panelPlace(pos) : undefined}>
          <header className="qa-head">
            <Logo className="qa-head-logo" size={38} />
            <div className="qa-head-text">
              <strong>{ASSISTANT_NAME}</strong>
              <span>Drywall project assistant</span>
            </div>
            <button type="button" className="qa-icon-btn" aria-label="Clear chat" title="Clear chat"
              onClick={clear} disabled={busy || messages.length === 0}>
              <Icon name="trash" size={16} />
            </button>
            {!embedded && <button type="button" className="qa-icon-btn" aria-label="Close assistant" title="Close" onClick={close}>
              <Icon name="close" size={16} />
            </button>}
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

      {!embedded && <button ref={launcherRef} type="button" className={`qa-launcher${open ? " is-open" : ""}`}
        aria-label={open ? "Close QTO Assistant" : "Open QTO Assistant"} aria-expanded={open}
        aria-controls="qto-assistant-panel" title={`${ASSISTANT_NAME} (drag to move)`} onClick={onLauncherClick}
        onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp}
        style={pos ? { left: pos.x, top: pos.y, right: "auto", bottom: "auto" } : undefined}>
        <Logo size={LAUNCHER} />
      </button>}
    </div>
  );
}
