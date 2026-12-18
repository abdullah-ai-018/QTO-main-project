import { ApiError, api } from "@/lib/api";
import type {
  AssistantCitation, AssistantClarification, AssistantHeightOption, AssistantHistoryTurn, AssistantMeasureAction, AssistantMessage,
  AssistantReply, AssistantStart, AssistantStatus,
} from "@/lib/types";

export const ASSISTANT_NAME = "QTO Assistant";
export const MAX_QUESTION_LENGTH = 600;
export const HISTORY_TURNS = 6;
const STORED_MESSAGES = 40;

/** Shown when the start call fails, so the panel always opens with the same welcome. */
export const FALLBACK_START: AssistantStart = {
  greeting:
    "Hello, I'm QTO Assistant. What would you like to know about your project? "
    + "I answer from the saved text of your project drawings.",
  suggestions: [
    "Give me a summary of this PDF.",
    "Which wall types are used in this project?",
    "What material is wall type 3A made of?",
  ],
  ready: false,
  note: "I could not check which pages are ready. Please try again in a moment.",
};

export const UNAVAILABLE_ANSWER = UNAVAILABLE_TEXT();

export type FailureKind = "offline" | "timeout" | "network" | "busy" | "server" | "unknown";

export const REPLY_TIMEOUT_MS = 90_000;

const FAILURE_TEXT: Record<FailureKind, string> = {
  offline: "You appear to be offline. Please check your internet connection, then try again.",
  timeout: "This is taking longer than expected, so I stopped waiting. Your connection may be slow. Please try again.",
  network: "I can't reach the QTO server. Your connection may be weak, or the server may be restarting. Please try again.",
  busy: "I'm receiving too many requests right now. Please wait a few seconds and try again.",
  server: "Something went wrong on our side while preparing the answer. Please try again in a moment.",
  unknown: UNAVAILABLE_TEXT(),
};

function UNAVAILABLE_TEXT() {
  return "I could not reach the assistant service just now. Please try again in a moment.";
}

/** Turns any failed call into a plain message that tells the estimator what actually went wrong. */
export function describeFailure(error: unknown): { kind: FailureKind; message: string } {
  let kind: FailureKind = "unknown";
  if (typeof navigator !== "undefined" && navigator.onLine === false) kind = "offline";
  else if (error instanceof ApiError) {
    kind = error.status === 429 ? "busy" : error.status >= 500 ? "server" : "unknown";
  } else if (error instanceof Error && error.name === "TimeoutError") kind = "timeout";
  else if (error instanceof TypeError) kind = "network";
  return { kind, message: FAILURE_TEXT[kind] };
}


const STATUSES: AssistantStatus[] = ["answered", "clarification", "no_answer", "out_of_scope", "other_trade", "unavailable", "not_ready"];

function clarification(value: unknown): AssistantClarification | null {
  if (!value || typeof value !== "object") return null;
  const entry = value as Record<string, unknown>;
  if (typeof entry.question !== "string" || !entry.question.trim()) return null;
  return { question: entry.question.trim().slice(0, 600),
    sheet_id: typeof entry.sheet_id === "string" ? entry.sheet_id.slice(0, 36) : null,
    file_id: typeof entry.file_id === "string" ? entry.file_id.slice(0, 36) : null };
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function textList(value: unknown, max: number): string[] {
  return Array.isArray(value)
    ? value.filter((v): v is string => typeof v === "string" && v.trim() !== "").map((v) => v.trim()).slice(0, max)
    : [];
}

function citations(value: unknown): AssistantCitation[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((raw): AssistantCitation[] => {
    if (!raw || typeof raw !== "object") return [];
    const c = raw as Record<string, unknown>;
    const label = text(c.label) || (text(c.sheet_number) ? `Sheet ${text(c.sheet_number)}` : "");
    if (!label) return [];
    return [{
      label,
      sheet_id: typeof c.sheet_id === "string" ? c.sheet_id : null,
      file_id: typeof c.file_id === "string" ? c.file_id : null,
      page_number: typeof c.page_number === "number" ? c.page_number : null,
      sheet_number: text(c.sheet_number),
      quote: text(c.quote),
    }];
  });
}

const HEIGHT_SOURCES = ["legend", "section", "traced", "drawing"];
const HEIGHT_METHODS = ["printed", "computed", "measured", "traced"];

/** Height chips: only entries with a real number, a label and a known source survive. */
function heightOptions(value: unknown): AssistantHeightOption[] {
  if (!Array.isArray(value)) return [];
  const out: AssistantHeightOption[] = [];
  for (const item of value.slice(0, 40)) {
    const o = (item && typeof item === "object" ? item : {}) as Record<string, unknown>;
    const feet = typeof o.height_ft === "number" && Number.isFinite(o.height_ft) ? o.height_ft : null;
    if (feet === null || typeof o.label !== "string" || !HEIGHT_SOURCES.includes(o.source as string)) continue;
    out.push({
      label: o.label.slice(0, 200),
      height_ft: feet,
      source: o.source as AssistantHeightOption["source"],
      sheet: typeof o.sheet === "string" && o.sheet ? o.sheet : null,
      page: typeof o.page === "number" ? o.page : null,
      method: HEIGHT_METHODS.includes(o.method as string) ? (o.method as AssistantHeightOption["method"]) : "printed",
      tag: typeof o.tag === "string" ? o.tag : "",
      note: typeof o.note === "string" ? o.note.slice(0, 300) : "",
    });
  }
  return out;
}

/** The measure button: only a wall type and the sheet to measure from; traced run ids are kept for the save. */
function measureAction(value: unknown): AssistantMeasureAction | null {
  const m = (value && typeof value === "object" ? value : null) as Record<string, unknown> | null;
  if (!m || typeof m.tag !== "string" || !m.tag) return null;
  const ids = Array.isArray(m.item_ids) ? m.item_ids.filter((id): id is string => typeof id === "string").slice(0, 50) : [];
  const runs = (Array.isArray(m.runs) ? m.runs : []).slice(0, 50).flatMap((r) => {
    const o = (r && typeof r === "object" ? r : {}) as Record<string, unknown>;
    if (typeof o.id !== "string" || !o.id) return [];
    return [{
      id: o.id,
      sheet: typeof o.sheet === "string" ? o.sheet.slice(0, 40) : "",
      length_ft: typeof o.length_ft === "number" && Number.isFinite(o.length_ft) ? o.length_ft : null,
      height: typeof o.height === "string" ? o.height.slice(0, 200) : "",
      split: o.split === true,
    }];
  });
  return {
    tag: m.tag.slice(0, 30), sheet_id: typeof m.sheet_id === "string" ? m.sheet_id : null, item_ids: ids,
    reason: typeof m.reason === "string" ? m.reason.slice(0, 200) : "", runs,
  };
}

/** The server shape is trusted only after it is checked here, so a malformed reply cannot break the panel. */
export function normalizeReply(raw: unknown): AssistantReply {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const answer = text(r.answer).trim();
  const status = STATUSES.includes(r.status as AssistantStatus)
    ? (r.status as AssistantStatus)
    : answer ? "answered" : "unavailable";
  return {
    answer: answer || UNAVAILABLE_ANSWER,
    status: answer ? status : "unavailable",
    citations: citations(r.citations),
    suggestions: textList(r.suggestions, 3),
    clarification: clarification(r.clarification),
    heightOptions: heightOptions(r.height_options),
    measure: measureAction(r.measure_action),
  };
}

export function normalizeStart(raw: unknown): AssistantStart {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const greeting = text(r.greeting).trim();
  if (!greeting) return FALLBACK_START;
  const suggestions = textList(r.suggestions, 3);
  return {
    greeting,
    suggestions: suggestions.length ? suggestions : FALLBACK_START.suggestions,
    ready: r.ready !== false,
    note: text(r.note).trim() || null,
  };
}

export async function fetchAssistantStart(projectId: string, sheetId?: string): Promise<AssistantStart> {
  const query = sheetId ? `?sheet_id=${encodeURIComponent(sheetId)}` : "";
  return normalizeStart(await api(`/projects/${projectId}/assistant/start${query}`));
}

export async function askAssistant(
  projectId: string, message: string, sheetId: string | undefined, history: AssistantHistoryTurn[],
  requestId?: string,
): Promise<AssistantReply> {
  const body: { message: string; sheet_id?: string; history: AssistantHistoryTurn[]; request_id?: string } = { message, history };
  if (requestId) body.request_id = requestId;
  if (sheetId) body.sheet_id = sheetId;
  const raw = await api(`/projects/${projectId}/assistant/chat`, {
    method: "POST", body, signal: AbortSignal.timeout(REPLY_TIMEOUT_MS),
  });
  return normalizeReply(raw);
}

/** The last turns of the conversation, without the welcome message, in the shape the API expects. */
export function historyFor(messages: AssistantMessage[]): AssistantHistoryTurn[] {
  return messages
    .filter((m) => !m.greeting && m.content.trim() !== "")
    .slice(-HISTORY_TURNS)
    .map((m) => {
      const pending = m.role === "assistant" ? clarification(m.clarification) : null;
      return { role: m.role, content: m.content, ...(pending ? { clarification: pending } : {}) };
    });
}

const storageKey = (projectId: string) => `qto-assistant:${projectId}`;

export function loadConversation(projectId: string): AssistantMessage[] {
  try {
    const raw = sessionStorage.getItem(storageKey(projectId));
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed)
      ? parsed.filter((m): m is AssistantMessage =>
        !!m && typeof m === "object" && typeof (m as AssistantMessage).id === "string"
        && ((m as AssistantMessage).role === "user" || (m as AssistantMessage).role === "assistant")
        && typeof (m as AssistantMessage).content === "string")
      : [];
  } catch {
    return [];
  }
}

export function saveConversation(projectId: string, messages: AssistantMessage[]) {
  try {
    sessionStorage.setItem(storageKey(projectId), JSON.stringify(messages.slice(-STORED_MESSAGES)));
  } catch {
    /* storage blocked or full: the chat still works for this visit */
  }
}

export function clearConversation(projectId: string) {
  try {
    sessionStorage.removeItem(storageKey(projectId));
  } catch {
    /* nothing to clear */
  }
}

let counter = 0;
export function messageId(): string {
  counter += 1;
  return `m${Date.now().toString(36)}${counter}`;
}
