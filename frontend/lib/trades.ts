"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useTrade } from "@/lib/routes";

/** One trade as the server describes it. The server decides which trades exist; the UI only draws them. */
export interface TradeInfo {
  key: string;
  label: string;
  status: string;          // "ready" | "planned"
  assistant_title: string;
  can_export: boolean;
  /** Whether this trade adds its own steps while a PDF is processed. */
  has_own_processing: boolean;
}

/**
 * Every trade a NEW job may be bid on (GET /trades). Use this only where someone is choosing trades.
 * Inside a project use `useProjectTrades`: a job is worked in the trades it was bid on, not in all of them.
 */
export function useTradeCatalogue(): { trades: TradeInfo[]; loading: boolean } {
  const [trades, setTrades] = useState<TradeInfo[]>([]);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let live = true;
    api<TradeInfo[]>("/trades")
      .then((list) => { if (live) setTrades(list); })
      .catch(() => undefined)
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, []);
  return { trades, loading };
}

/**
 * The trades THIS project was bid on. Every screen inside a project follows this list, so an estimator is never
 * offered a trade the job is not bid on. `reloadKey` changes when the project's trades are edited.
 * `error` is kept apart from an empty list: a request that failed must not read as "this job has no trades".
 */
export function useProjectTrades(projectId: string | undefined, reloadKey: unknown = 0):
  { trades: TradeInfo[]; loading: boolean; error: string } {
  const [trades, setTrades] = useState<TradeInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!projectId) return;
    let live = true;
    setLoading(true);
    setError("");
    api<TradeInfo[]>(`/projects/${projectId}/trades`)
      .then((list) => { if (live) setTrades(list); })
      .catch((e: Error) => { if (live) setError(e.message || "The job's trades could not be read."); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [projectId, reloadKey]);
  return { trades, loading, error };
}

/**
 * The trade to use inside a project: the one in the URL or last used, held to the trades this job was bid on. A link
 * built with the remembered trade alone could open another job in a trade it was never bid on.
 */
export function useJobTrade(projectId: string | undefined, reloadKey: unknown = 0) {
  const remembered = useTrade();
  const job = useProjectTrades(projectId, reloadKey);
  const bidOn = !job.trades.length || job.trades.some((t) => t.key === remembered);
  return { ...job, trade: bidOn ? remembered : job.trades[0].key };
}
