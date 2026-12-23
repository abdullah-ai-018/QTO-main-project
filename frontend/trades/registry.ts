import dynamic from "next/dynamic";
import PlannedTrade from "./PlannedTrade";
import { DEFAULT_TRADE } from "./constants";
import type { TradeConfig } from "./types";

/**
 * Every trade the UI knows. To add one: create frontend/trades/<trade>/ with its Workspace, add a line here, and add the
 * same key in backend/app/trades/registry.py. Which of them are offered is decided by the backend (GET /trades,
 * ENABLED_TRADES), so switching a trade off needs no frontend change.
 */
export const TRADES: Record<string, TradeConfig> = {
  drywall: {
    id: "drywall", label: "Drywall", status: "ready", accent: "#2563eb", exportSlug: "drywall_takeoff",
    assistantTitle: "Drywall project assistant",
    Workspace: dynamic(() => import("./drywall/DrywallWorkspace"), { ssr: false }),
  },
  flooring: {
    id: "flooring", label: "Flooring", status: "ready", accent: "#16a34a", exportSlug: "flooring_takeoff",
    assistantTitle: "Flooring project assistant",
    Workspace: dynamic(() => import("./flooring/FlooringWorkspace"), { ssr: false }),
  },
  roofing: {
    id: "roofing", label: "Roofing", status: "ready", accent: "#d97706", exportSlug: "roofing_takeoff",
    assistantTitle: "Roofing project assistant",
    Workspace: dynamic(() => import("./roofing/RoofingWorkspace"), { ssr: false }),
  },
};

export { DEFAULT_TRADE };
export const tradeOf = (id?: string | null): TradeConfig | null =>
  id && Object.prototype.hasOwnProperty.call(TRADES, id) ? TRADES[id] : null; // "constructor" or "toString" are not trades
