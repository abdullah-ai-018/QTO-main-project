"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";
import { api } from "@/lib/api";
import type { PlanFile } from "@/lib/types";

type Summary = {
  document_id: string;
  page_count: number;
  saved_pages: number;
  ready_pages: number;
  needs_ocr_pages: number;
  failed_pages: number;
  status: "indexing" | "ready" | "partial" | "failed" | "unindexed";
  updated_at: string | null;
};
type StoredPage = {
  id: string;
  page_number: number;
  sheet_number: string | null;
  title: string | null;
  status: string;
  categories: { id: string; kind: string }[];
};
type Hit = {
  id: string;
  document_id: string;
  page_id: string;
  page_number: number;
  sheet_number: string | null;
  title: string | null;
  text: string;
  source: string | null;
  box: [number, number, number, number] | null;
};
type PageResults<T, K extends string> = Record<K, T[]> & { next_offset: number | null };
type Pages = PageResults<StoredPage, "pages">;
type SearchResults = PageResults<Hit, "hits">;

const STATUS = {
  indexing: "Indexing",
  ready: "Ready",
  partial: "Needs review",
  failed: "Failed",
  unindexed: "Unindexed",
};

function readable(value: string) {
  return value.replaceAll("_", " ");
}

function sheetLink(projectId: string, pageId: string, box?: Hit["box"]) {
  const path = `/projects/${projectId}/sheets/${pageId}`;
  if (!box || box.length !== 4 || !box.every(Number.isFinite)) return path;
  const [x0, y0, x1, y1] = box;
  return `${path}?at=${Math.round((x0 + x1) / 2)},${Math.round((y0 + y1) / 2)}`;
}

function ContextPages({ projectId, fileId, updatedAt }: { projectId: string; fileId: string; updatedAt: string | null }) {
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState<Pages | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let current = true;
    setError("");
    api<Pages>(`/files/${fileId}/document-context?offset=${offset}`)
      .then((pages) => { if (current) setResult(pages); })
      .catch((problem: Error) => { if (current) setError(problem.message); });
    return () => { current = false; };
  }, [fileId, offset, updatedAt]);
  if (error) return <p className="small error" role="alert">{error}</p>;
  if (!result) return <p className="small muted" role="status">Loading saved pages…</p>;
  if (!result.pages.length) return <p className="small muted">No saved page context yet.</p>;
  return (
    <div className="table-wrap" style={{ marginBottom: 10 }}>
      <table className="list small">
        <thead><tr><th>Source page</th><th>Categories</th><th>Context status</th></tr></thead>
        <tbody>
          {result.pages.map((page) => (
            <tr key={page.id}>
              <td><Link href={sheetLink(projectId, page.id)}>{page.sheet_number || `Page ${page.page_number}`}</Link>
                {page.sheet_number && <span className="muted"> · PDF page {page.page_number}</span>}
                {page.title && <div className="muted">{page.title}</div>}
              </td>
              <td>{[...new Set(page.categories.map(({ kind }) => readable(kind)))].join(", ") || "Uncategorized"}</td>
              <td>{page.status === "needs_ocr" ? "OCR needed" : STATUS[page.status as keyof typeof STATUS] || readable(page.status)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {(offset > 0 || result.next_offset !== null) && (
        <div className="row" style={{ gap: 8, marginTop: 8 }}>
          {offset > 0 && <button type="button" className="small" onClick={() => setOffset(Math.max(0, offset - 25))}>Previous pages</button>}
          {result.next_offset !== null && (
            <button type="button" className="small" onClick={() => setOffset(result.next_offset!)}>Next pages</button>
          )}
        </div>
      )}
    </div>
  );
}

export default function DocumentContext({ projectId, files }: { projectId: string; files: PlanFile[] }) {
  const [opened, setOpened] = useState(false);
  const [documents, setDocuments] = useState<Summary[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [pollUntil, setPollUntil] = useState(0);
  const [retrying, setRetrying] = useState<string | null>(null);
  const [retryMessage, setRetryMessage] = useState("");
  const [retryError, setRetryError] = useState("");
  const [pageFileId, setPageFileId] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [fileFilter, setFileFilter] = useState("");
  const [submitted, setSubmitted] = useState<{ query: string; fileId: string } | null>(null);
  const [search, setSearch] = useState<SearchResults | null>(null);
  const [searchError, setSearchError] = useState("");
  const [searching, setSearching] = useState(false);
  const generation = useRef(0);
  const path = `/projects/${projectId}/document-context`;
  const fileState = files.map((file) => `${file.id}:${file.status}:${file.pages_done}`).join(",");

  useEffect(() => {
    if (!opened) return;
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const result = await api<{ documents: Summary[] }>(path);
        if (!current) return;
        setDocuments(result.documents);
        setLoadError("");
        if (result.documents.some((item) => item.status === "indexing") || Date.now() < pollUntil) {
          timer = setTimeout(load, 3000);
        }
      } catch (problem) {
        if (current) setLoadError((problem as Error).message);
      }
    }
    void load();
    return () => { current = false; clearTimeout(timer); };
  }, [opened, path, fileState, refresh, pollUntil]);

  const sources = new Map(files.map((file) => [file.id, file]));

  async function retry(document: Summary) {
    setRetrying(document.document_id);
    setRetryError("");
    setRetryMessage("");
    try {
      await api(`/files/${document.document_id}/document-context/retry`, { method: "POST" });
      setRetryMessage(`Context indexing requested for ${sources.get(document.document_id)?.filename || "this PDF"}.`);
      setPollUntil(Date.now() + 120_000);
      setRefresh((value) => value + 1);
    } catch (problem) {
      setRetryError((problem as Error).message);
    } finally {
      setRetrying(null);
    }
  }

  async function find(query: string, fileId: string, offset = 0) {
    const request = ++generation.current;
    setSearching(true);
    setSearchError("");
    if (!offset) {
      setSubmitted({ query, fileId });
      setSearch(null);
    }
    const params = new URLSearchParams({ q: query, offset: String(offset) });
    if (fileId) params.set("file_id", fileId);
    try {
      const result = await api<SearchResults>(`${path}/search?${params}`);
      if (request === generation.current) {
        setSearch((previous) => offset && previous
          ? { ...result, hits: [...previous.hits, ...result.hits] }
          : result);
      }
    } catch (problem) {
      if (request === generation.current) setSearchError((problem as Error).message);
    } finally {
      if (request === generation.current) setSearching(false);
    }
  }

  return (
    <details className="panel" style={{ padding: "10px 16px" }} onToggle={(event) => setOpened(event.currentTarget.open)}>
      <summary><strong>Saved PDF context</strong></summary>
      {loadError && (
        <div className="row small" style={{ gap: 8, marginTop: 8 }}>
          <span className="error" role="alert">{loadError}</span>
          <button type="button" className="small" onClick={() => setRefresh((value) => value + 1)}>Reload context</button>
        </div>
      )}
      {!documents && !loadError && opened && <div className="small muted" role="status">Loading context status…</div>}
      {!!documents?.length && (
        <div className="table-wrap" style={{ marginTop: 8 }}>
          <table className="list small">
            <thead><tr><th>PDF</th><th>Saved context</th><th>Source pages</th></tr></thead>
            <tbody>
              {documents.map((document) => (
                <tr key={document.document_id}>
                  <td>{sources.get(document.document_id)?.filename || "PDF"}</td>
                  <td>
                    {document.page_count > 0 && <>{document.saved_pages} / {document.page_count} pages stored · </>}
                    {STATUS[document.status] || readable(document.status)}
                    {!!(document.needs_ocr_pages || document.failed_pages) && (
                      <div className="xs warn">
                        {[
                          document.needs_ocr_pages > 0 && `${document.needs_ocr_pages} need OCR`,
                          document.failed_pages > 0 && `${document.failed_pages} failed`,
                        ].filter(Boolean).join(" · ")}
                      </div>
                    )}
                  </td>
                  <td>
                    <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                      {document.saved_pages > 0 && (
                        <button type="button" className="small" onClick={() => setPageFileId(
                          pageFileId === document.document_id ? null : document.document_id,
                        )}>{pageFileId === document.document_id ? "Hide pages" : "View pages"}</button>
                      )}
                      {document.status !== "ready" && sources.get(document.document_id)?.status === "ready" && (
                        <button type="button" className="small" disabled={retrying !== null} onClick={() => void retry(document)}>
                          {retrying === document.document_id ? "Requesting…" : document.status === "unindexed" ? "Index saved PDF" : "Retry context"}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {retryMessage && <p className="small muted" role="status">{retryMessage}</p>}
      {retryError && <p className="small error" role="alert">{retryError}</p>}
      {pageFileId && sources.has(pageFileId) && (
        <ContextPages key={pageFileId} projectId={projectId} fileId={pageFileId}
          updatedAt={documents?.find((document) => document.document_id === pageFileId)?.updated_at ?? null} />
      )}
      <form className="row" style={{ gap: 8, flexWrap: "wrap", marginTop: 12 }} onSubmit={(event) => {
        event.preventDefault();
        if (q.trim()) void find(q.trim(), fileFilter);
      }}>
        <div className="search" style={{ flex: "1 1 200px" }}>
          <Icon name="search" size={15} />
          <input type="search" maxLength={200} value={q} placeholder="Wall tag, sheet number or note"
            onChange={(event) => setQ(event.target.value)} aria-label="Search saved PDF context" />
        </div>
        <select aria-label="PDF to search" value={fileFilter} onChange={(event) => setFileFilter(event.target.value)}>
          <option value="">All PDFs</option>
          {files.map((file) => <option key={file.id} value={file.id}>{file.filename}</option>)}
        </select>
        <button type="submit" disabled={searching || !q.trim()}>{searching ? "Searching…" : "Search context"}</button>
      </form>
      {searchError && <p className="small error" role="alert">{searchError}</p>}
      {search && (
        <div className="small" style={{ marginTop: 10 }} aria-live="polite">
          {!search.hits.length && <span className="muted">No saved matches.</span>}
          {search.hits.map((hit) => (
            <div key={hit.id} style={{ borderTop: "1px solid var(--rule)", padding: "8px 0", overflowWrap: "anywhere" }}>
              <Link href={sheetLink(projectId, hit.page_id, hit.box)}>
                {hit.sheet_number ? `${hit.sheet_number} · PDF page ${hit.page_number}` : `PDF page ${hit.page_number}`}
              </Link>
              <span className="muted"> · {sources.get(hit.document_id)?.filename || "PDF"}{hit.source && ` · ${readable(hit.source)}`}</span>
              <div>{hit.text}</div>
            </div>
          ))}
          {search.next_offset !== null && submitted && (
            <button type="button" className="small" disabled={searching}
              onClick={() => void find(submitted.query, submitted.fileId, search.next_offset!)}>More results</button>
          )}
        </div>
      )}
    </details>
  );
}
