"use client";

import { useState } from "react";
import Icon from "@/components/layout/Icon";
import { downloadFile } from "@/lib/api";
import type { TradeInfo } from "@/lib/trades";
import { TRADES } from "@/trades/registry";

/**
 * "Quantities & export" for a trade other than drywall. Drywall's own tab adds up boards, studs and mud, none of which
 * mean anything to another trade, so this offers that trade's downloads and nothing made up.
 */
export default function TradeExport({ projectId, trade }: { projectId: string; trade: TradeInfo }) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  async function get(ext: "xlsx" | "csv", which: string) {
    setBusy(`${which}-${ext}`);
    setError("");
    const name = which === "all" ? "all_trades_takeoff" : TRADES[which]?.exportSlug ?? `${which}_takeoff`;
    try {
      await downloadFile(`/projects/${projectId}/export.${ext}?trade=${which}`, `${name}.${ext}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h2 style={{ margin: 0 }}>{trade.label} quantities</h2>
          <div className="xs muted" style={{ marginTop: 2 }}>
            {trade.can_export ? "What you have measured on this job, with anything still to confirm." : `${trade.label} has no download yet.`}
          </div>
        </div>
        <span className="spacer" />
        {trade.can_export && (
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <button onClick={() => get("csv", trade.key)} disabled={!!busy}>
              <Icon name="download" size={15} />{busy === `${trade.key}-csv` ? "Exporting..." : "CSV"}
            </button>
            <button onClick={() => get("xlsx", "all")} disabled={!!busy} title="Every trade on this job in one Excel file">
              <Icon name="download" size={15} />{busy === "all-xlsx" ? "Exporting..." : "All trades (Excel)"}
            </button>
            <button className="primary" onClick={() => get("xlsx", trade.key)} disabled={!!busy}>
              <Icon name="download" size={15} />{busy === `${trade.key}-xlsx` ? "Exporting..." : "Export to Excel"}
            </button>
          </div>
        )}
      </div>
      {error && <div className="error" role="alert" style={{ padding: "0 16px" }}>{error}</div>}
    </section>
  );
}
