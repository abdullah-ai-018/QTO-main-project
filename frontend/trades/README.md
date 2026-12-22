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
  flooring/          FlooringWorkspace.tsx, components/, lib/, flooring.css (manual takeoff; no auto room finding yet)
  roofing/           (create when you start)
```

Rules: a trade never imports another trade (`backend/tests/test_trade_boundaries.py` checks this). Links to a plan go
through `lib/routes.ts` (`sheetHref`), never a hand-written path. API calls for a trade's data pass `?trade=<trade>`.

Start a trade: `flooring/FlooringWorkspace.tsx` is the short example to copy (one screen that composes the shared
`components/viewer/Viewer` with its own panel); `drywall/DrywallWorkspace.tsx` is the full one. Then set `Workspace` in
`registry.ts` and change `status` to `"ready"` there and in `backend/app/trades/<trade>/__init__.py`.

The app's colours are not global. Every viewer rule is written as `:root[data-theme] .viewer-shell ...`, so a trade's
screen only gets the black-and-yellow theme if it does both of these:

```tsx
import "@/components/viewer/viewer-night.css";   // the colours and the theme variables
import "@/components/viewer/viewer-studio.css";  // the layout of the bar, panels and stage
import "./<trade>.css";                          // last, so the trade's own rules win

<div className="viewer-shell <trade>-shell">   // without this class the screen comes out plain white
  <ViewerHeader ... />
  <div className="viewer-body">
    <aside className="<trade>-panel">...</aside>
    <div className="stage"><Viewer ... /></div>  {/* Viewer draws its own .canvas-wrap */}
  </div>
</div>
```

Write the trade's own CSS inside `:root[data-theme] .viewer-shell` too, and use the theme variables
(`--ink`, `--graphite`, `--faint`, `--surface`, `--rule`) with `#fce011` as the accent, so it cannot drift from the
rest of the app or leak into another screen. `react-loadable-manifest.json` in the build lists the CSS each workspace
pulls in: a trade's list should match drywall's, plus its own file last.

Give `ViewerHeader` real `tabs`. With `tabs={[]}` the menu bar is empty and the header looks broken.

The plan screen has **no trade picker**, and must not grow one. A sheet is opened for one trade's work; changing trade
means going back to the project page and picking again. The picker lives there, in `components/layout/TradeSwitcher`,
and lists only the trades the job was bid on (`useProjectTrades` in `lib/trades.ts`). `TradeWorkspace` refuses a trade
the job is not bid on, so an old link cannot start work that would never be exported.

What a trade must not do: hard-code the conditions or sizes its estimator uses. Flooring reads them from
`/trades/flooring/condition-types`, so the rules live once, in the backend.
