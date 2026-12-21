"use client";

import { notFound, useParams } from "next/navigation";
import { tradeOf } from "./registry";

/** The plan screen of the trade named in the URL (/projects/ID/<trade>/sheets/SHEET). An unknown trade is a 404. */
export default function TradeWorkspace() {
  const { trade } = useParams<{ trade: string }>();
  const config = tradeOf(trade);
  if (!config) notFound();
  const Workspace = config.Workspace;
  return <Workspace />;
}
