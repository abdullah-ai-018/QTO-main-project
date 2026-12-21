"use client";

import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { rememberTrade, sheetHref, useTrade } from "@/lib/routes";
import { TRADES } from "@/trades/registry";
import "./trade-switcher.css";

interface TradeInfo { key: string; label: string; status: string }

/**
 * Drywall | Flooring | Roofing. The list comes from the server (only trades switched on), the colours from trades/registry.
 * Choosing a trade opens the SAME plan in that trade's box; the PDFs and their processing are shared by all trades.
 */
export default function TradeSwitcher({ projectId }: { projectId: string }) {
  const router = useRouter();
  const current = useTrade();
  const { sheetId } = useParams<{ sheetId?: string }>();
  const [trades, setTrades] = useState<TradeInfo[]>([]);

  useEffect(() => {
    let live = true;
    api<TradeInfo[]>("/trades").then((list) => { if (live) setTrades(list); }).catch(() => undefined);
    return () => { live = false; };
  }, []);

  if (trades.length < 2) return null; // one trade switched on: nothing to choose

  const choose = (key: string) => {
    rememberTrade(key);
    if (sheetId) router.push(sheetHref(projectId, sheetId, key));
    else router.refresh();
  };

  return (
    <div className="trade-switcher" role="tablist" aria-label="Trade">
      {trades.map((t) => {
        const on = t.key === current;
        return (
          <button key={t.key} type="button" role="tab" aria-selected={on} className={`ts-tab${on ? " on" : ""}`}
            style={{ ["--ts-accent" as string]: TRADES[t.key]?.accent ?? "#555" }}
            title={t.status === "planned" ? `${t.label} (not built yet)` : t.label} onClick={() => choose(t.key)}>
            {t.label}
          </button>
        );
      })}
    </div>
  );
}
