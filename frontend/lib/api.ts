"use client";

import { useEffect, useState } from "react";

export const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

/** The login lives in an HttpOnly cookie the API sets; page scripts never see the token.
 *  Older builds kept it in localStorage, so drop any copy left there. */
function forgetOldToken() {
  try {
    localStorage.removeItem("dw_token");
  } catch {
    /* storage blocked: nothing to remove */
  }
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

type Opts = { method?: string; body?: unknown; form?: FormData };

async function request(path: string, opts: Opts = {}): Promise<Response> {
  const headers: Record<string, string> = {};
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const send = () => fetch(API_URL + path, {
    method: opts.method || (body ? "POST" : "GET"), headers, body, credentials: "include",
  });
  let res = await send();
  if (res.status === 401 && !path.startsWith("/auth/")) {
    // The open-access session lapsed: open it again and repeat the request once. The login page is never shown.
    const opened = await fetch(API_URL + "/auth/open", { method: "POST", credentials: "include" });
    if (opened.ok) res = await send();
  }
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const j = await res.json();
      msg = typeof j.detail === "string" ? j.detail : j.detail?.[0]?.msg || JSON.stringify(j.detail);
    } catch {
      /* keep status text */
    }
    throw new ApiError(res.status, msg);
  }
  return res;
}

export async function api<T = unknown>(path: string, opts: Opts = {}): Promise<T> {
  const res = await request(path, opts);
  if (res.status === 204) return undefined as T;
  return res.json();
}

export async function apiBlob(path: string): Promise<Blob> {
  return (await request(path)).blob();
}

export async function downloadFile(path: string, fallbackName: string) {
  const res = await request(path);
  const cd = res.headers.get("Content-Disposition") || "";
  const name = /filename="([^"]+)"/.exec(cd)?.[1] || fallbackName;
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Loads an authenticated image as an object URL (keeps the token out of URLs). */
export function useAuthedImage(path: string | null, onError?: () => void): string | null {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!path) return;
    let objectUrl: string | null = null;
    let cancelled = false;
    apiBlob(path)
      .then((b) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(b);
        setUrl(objectUrl);
      })
      .catch(() => {
        setUrl(null);
        if (!cancelled) onError?.();
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
    // Only a new path loads again; a new callback alone does not.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path]);
  return url;
}

/** Checks session (or open-access if configured); otherwise sends unauthenticated users to /login. */
export function useRequireAuth(): boolean {
  const [ok, setOk] = useState(false);
  useEffect(() => {
    forgetOldToken();
    api("/auth/me")
      .then(() => setOk(true))
      .catch(() =>
        api("/auth/open", { method: "POST" })
          .then(() => setOk(true))
          .catch(() => {
            setOk(false);
            if (!window.location.pathname.startsWith("/login")) {
              window.location.replace("/login");
            }
          }),
      );
  }, []);
  return ok;
}

/** A file upload that reports how much has been sent (fetch cannot), signed in like every other call. */
export function uploadWithProgress<T>(path: string, form: FormData, onProgress: (percent: number) => void): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", API_URL + path);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress((e.loaded / e.total) * 100); };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress(100);
        resolve(JSON.parse(xhr.responseText) as T);
        return;
      }
      let message = xhr.statusText;
      try {
        const detail = JSON.parse(xhr.responseText).detail;
        message = typeof detail === "string" ? detail : detail?.[0]?.msg || message;
      } catch { /* keep the status text */ }
      reject(new ApiError(xhr.status, message));
    };
    xhr.onerror = () => reject(new ApiError(0, "The upload was interrupted. Check your connection and try again."));
    xhr.send(form);
  });
}
