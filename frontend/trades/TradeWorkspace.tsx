"use client";

import Link from "next/link";
import { notFound, useParams } from "next/navigation";
import PlanLoading from "@/components/viewer/PlanLoading";
import { useProjectTrades } from "@/lib/trades";
import { tradeOf } from "./registry";

/**
 * The plan screen of the trade named in the URL (/projects/ID/<trade>/sheets/SHEET).
 *
 * A trade that does not exist is a 404. A trade that exists but that this job was not bid on is refused with a way
 * back: a bookmark or an old link must not start work in a trade nobody chose, and the quantities would never be
 * exported. The trade is changed on the project page, not here, because a sheet is opened for one trade's work.
 */
export default function TradeWorkspace() {
  const { id, trade } = useParams<{ id: string; trade: string }>();
  const config = tradeOf(trade);
  const { trades, loading, error } = useProjectTrades(id);

  if (!config) notFound();

  // Nothing of the trade's screen is mounted until we know the job is bid on it: it would start reading and offering
  // tools for work that may never be exported.
  // Drywall, the original screen, opens at once as it always has and is only refused when the job is known not to be
  // bid on it.
  const unknown = loading || !!error;
  if (unknown && trade === "drywall") return <config.Workspace />;
  if (loading) return <div className="canvas-wrap"><PlanLoading /></div>;
  if (error) {
    return (
      <main className="page" style={{ padding: 32, maxWidth: 560 }}>
        <h1 style={{ fontSize: 18, margin: "0 0 8px" }}>This plan could not be opened</h1>
        <p className="small muted" role="alert">{error}</p>
        <p style={{ marginTop: 16, display: "flex", gap: 16, alignItems: "center" }}>
          <button type="button" className="primary" onClick={() => window.location.reload()}>Try again</button>
          <Link href={`/projects/${id}`}>← Back to the project</Link>
        </p>
      </main>
    );
  }
  const bidOn = trades.some((t) => t.key === trade);
  if (!bidOn) {
    const names = trades.map((t) => t.label).join(", ");
    return (
      <main className="page" style={{ padding: 32, maxWidth: 560 }}>
        <h1 style={{ fontSize: 18, margin: "0 0 8px" }}>This job is not bid on {config.label}</h1>
        <p className="small muted" style={{ lineHeight: 1.6 }}>
          {names ? `It is bid on ${names}.` : "It has no trades yet."} Open the project to pick a trade, or add
          {` ${config.label.toLowerCase()}`} to the job there.
        </p>
        <p style={{ marginTop: 16 }}><Link href={`/projects/${id}`}>← Back to the project</Link></p>
      </main>
    );
  }

  const Workspace = config.Workspace;
  return <Workspace />;
}
