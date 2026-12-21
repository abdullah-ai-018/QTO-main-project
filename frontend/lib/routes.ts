import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { DEFAULT_TRADE } from "@/trades/constants";

const KEY = "protake.trade";
const EVENT = "protake-trade";

/** The plan screen of a sheet in a trade. All links to a plan go through here, so trades never hard-code each other's paths. */
export const sheetHref = (projectId: string, sheetId: string, trade: string = DEFAULT_TRADE) =>
  `/projects/${projectId}/${trade}/sheets/${sheetId}`;

/** The trade the person last worked in (remembered in this browser), drywall until they choose another. */
export function rememberedTrade(): string {
  try { return window.localStorage.getItem(KEY) || DEFAULT_TRADE; } catch { return DEFAULT_TRADE; }
}
export function rememberTrade(trade: string): void {
  try { window.localStorage.setItem(KEY, trade); } catch { /* private mode: the URL still carries the trade */ }
  window.dispatchEvent(new CustomEvent(EVENT, { detail: trade })); // every useTrade() on screen follows at once
}

/** The trade of the current screen: from the URL when it has one, else the remembered one. */
export function useTrade(): string {
  const params = useParams<{ trade?: string }>();
  const [remembered, setRemembered] = useState(DEFAULT_TRADE);
  useEffect(() => {
    setRemembered(rememberedTrade());
    const follow = (e: Event) => setRemembered((e as CustomEvent<string>).detail || DEFAULT_TRADE);
    window.addEventListener(EVENT, follow);
    return () => window.removeEventListener(EVENT, follow);
  }, []);
  const fromUrl = Array.isArray(params?.trade) ? params.trade[0] : params?.trade;
  return fromUrl || remembered;
}
