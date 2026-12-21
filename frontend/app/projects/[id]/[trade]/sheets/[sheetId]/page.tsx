import TradeWorkspace from "@/trades/TradeWorkspace";

/** One plan screen per trade. The page itself knows no trade: trades/registry.ts decides what opens. */
export default function TradeSheetPage() {
  return <TradeWorkspace />;
}
