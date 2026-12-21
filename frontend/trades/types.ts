import type { ComponentType } from "react";

/** What the shared app needs to know about a trade. Everything trade-specific lives in frontend/trades/<trade>/. */
export interface TradeConfig {
  id: string;                   // "drywall" - the URL segment, the API ?trade= value and the database `trade` column
  label: string;                // "Drywall"
  status: "ready" | "planned";  // planned = the box exists, its tools are not built yet
  accent: string;               // the trade's colour in the switcher
  exportSlug: string;           // downloaded file name part
  assistantTitle: string;       // subtitle of the floating assistant
  Workspace: ComponentType;     // the whole plan screen of this trade (the shared viewer + this trade's panels and popups)
}
