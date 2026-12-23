/**
 * Reading a plan's rooms runs as a background job that takes a few minutes: POST starts it, and its status is asked for
 * until it is done or has failed. Aborting the signal stops the waiting (the server's job is not cancelled).
 */
import { api, ApiError } from "@/lib/api";
import type { Analysis } from "../components/FlooringReview";

export interface JobProgress {
  step: string;
  done: number;
  total: number; // 0: nothing to count
}

interface JobStatus extends JobProgress {
  status: "running" | "done" | "failed";
  result: Analysis | null;
  error: string;
}

const POLL_MS = 2000;
const MAX_POLL_ERRORS = 5; // in a row

/** Waits, and returns early when the signal aborts. */
function pause(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const finish = () => {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = window.setTimeout(finish, ms);
    signal.addEventListener("abort", finish);
  });
}

export async function analyzeSheet(trade: string, sheetId: string, signal: AbortSignal, onProgress: (p: JobProgress) => void): Promise<Analysis> {
  const { job_id } = await api<{ job_id: string }>(`/trades/${trade}/sheets/${sheetId}/analyze`, { method: "POST", body: {}, signal });
  let failures = 0;
  while (!signal.aborted) {
    let job: JobStatus | null = null;
    try {
      job = await api<JobStatus>(`/trades/${trade}/jobs/${job_id}`, { signal });
      failures = 0;
    } catch (e) {
      if (signal.aborted) break;
      if (e instanceof ApiError && e.status === 404) throw new Error("The takeoff was lost, probably because the server restarted. Run Takeoff again.");
      if (++failures >= MAX_POLL_ERRORS) throw new Error(`Could not get the takeoff's progress (${(e as Error).message}). Check the connection and run it again.`);
    }
    if (signal.aborted) break;
    if (job) {
      if (job.status === "failed") throw new Error(job.error || "The takeoff failed. Run it again.");
      if (job.status === "done") {
        if (!job.result) throw new Error("The takeoff finished without a result. Run it again.");
        return job.result;
      }
      onProgress({ step: job.step, done: job.done, total: job.total });
    }
    await pause(POLL_MS, signal);
  }
  throw new DOMException("Stopped waiting for the takeoff.", "AbortError");
}
