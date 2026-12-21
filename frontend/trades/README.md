# frontend/trades

One folder per trade. The plan screen, panels, popups and calculators of a trade live in its folder; everything shared
(viewer, header, assistant, API client, geometry) stays in `components/` and `lib/`.

```
trades/
  types.ts           TradeConfig: what the shared app needs to know about a trade
  registry.ts        the list of trades (add a line to add a trade)
  constants.ts       DEFAULT_TRADE
  TradeWorkspace.tsx picks the trade's Workspace from the URL (/projects/ID/<trade>/sheets/SHEET)
  PlannedTrade.tsx   what a trade shows until its tools are built
  drywall/           the original product: DrywallWorkspace.tsx, components/, lib/
  flooring/          (create when you start)
  roofing/           (create when you start)
```

Rules: a trade never imports another trade (`backend/tests/test_trade_boundaries.py` checks this). Links to a plan go
through `lib/routes.ts` (`sheetHref`), never a hand-written path. API calls for a trade's data pass `?trade=<trade>`.

Start a trade: copy the idea of `drywall/DrywallWorkspace.tsx` (compose the shared `components/viewer/*` with your own panels),
set `Workspace` in `registry.ts`, change `status` to `"ready"` there and in `backend/app/trades/<trade>/__init__.py`.
