"use client";

import { useEffect, useRef, useState } from "react";

export const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

type Opts = { method?: string; body?: unknown; form?: FormData; signal?: AbortSignal };

async function request(path: string, opts: Opts = {}): Promise<Response> {
  const headers: Record<string, string> = {};
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const res = await fetch(API_URL + path, {
    method: opts.method || (body ? "POST" : "GET"), headers, body, signal: opts.signal,
  });
  if (!res.ok) {
    let msg = res.statusText || `Request failed (HTTP ${res.status}).`;
    try {
      const j = await res.json();
      msg = typeof j.detail === "string" ? j.detail : j.detail?.[0]?.msg || msg;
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

/** Loads a full-size image and releases it when the requested image changes. */
export function useApiImage(path: string | null, onError?: () => void): string | null {
  const [image, setImage] = useState<{ path: string; url: string; signal: AbortSignal } | null>(null);
  const onErrorRef = useRef(onError);
  useEffect(() => { onErrorRef.current = onError; }, [onError]);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let objectUrl: string | null = null;
    request(path, { signal: controller.signal })
      .then((response) => response.blob())
      .then((b) => {
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(b);
        setImage({ path, url: objectUrl, signal: controller.signal });
      })
      .catch(() => {
        if (!controller.signal.aborted) onErrorRef.current?.();
      });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [path]);
  return image?.path === path && !image.signal.aborted ? image.url : null;
}

/** A file upload that reports how much has been sent (fetch cannot). */
export function uploadWithProgress<T>(path: string, form: FormData, onProgress: (percent: number) => void): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", API_URL + path);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress((e.loaded / e.total) * 100); };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          const result = JSON.parse(xhr.responseText) as T;
          onProgress(100);
          resolve(result);
        } catch {
          reject(new ApiError(xhr.status, "The server returned an unreadable upload response."));
        }
        return;
      }
      let message = xhr.statusText || `Upload failed (HTTP ${xhr.status}).`;
      try {
        const detail = JSON.parse(xhr.responseText).detail;
        message = typeof detail === "string" ? detail : detail?.[0]?.msg || message;
      } catch { /* keep the status text */ }
      reject(new ApiError(xhr.status, message));
    };
    xhr.onerror = () => reject(new ApiError(0, "The upload was interrupted. Check your connection and try again."));
    xhr.onabort = xhr.onerror;
    xhr.send(form);
  });
}
